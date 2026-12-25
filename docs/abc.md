# abc, the Agent Base Console

This page is the manual of abc: its options, keys, commands and settings, and what differs from agent to agent. To install it, see [Install](install.md). What it cannot do yet is in [Known limits](known-limits.md).

Words used here: *the agent* is the one you talk to in the window (Claude Code, Codex, Antigravity's `agy`, or a model from NVIDIA or OpenRouter). A *sub-agent* is one that it starts for a part of the work, and such a piece of work is a *job*. The *bridge* is agent-bridge, abc's lite version, which other programs use without the window. The *state folder* is `~/.agent-bridge`, or the folder that `AGENT_BRIDGE_STATE_DIR` names.

- [Starting abc](#starting-abc)
- [Using the window](#using-the-window)
- [What the agents can use](#what-the-agents-can-use)
- [From your phone: Discord](#from-your-phone-discord)
- [Fewer tokens, and a memory of your work](#fewer-tokens-and-a-memory-of-your-work)
- [What differs by agent](#what-differs-by-agent)
- [Without the window](#without-the-window)

## Starting abc

`abc` is the Agent Base Console: a terminal chat app for working with coding agents. The [one-line install](install.md#install-abc-with-one-line) installs it with everything it needs. Its window is a program of its own that comes with the install. The optional extra `chat` adds the package that reads PDF files for `abc page`. In a clone:

```
uv sync --extra chat
uv run abc
```

As a uv tool without the script:

```
uv tool install --python 3.12 "agent-bridge[chat] @ git+https://github.com/Ashwin-RN/agent-bridge"
```

That takes the newest version of each package abc uses. The script takes the versions the project is tested with instead: `constraints.txt` of the same ref, given to uv with `-c` (`uv tool install` takes it from uv 0.5.6). The package is not on PyPI: install it from Git, never by its name alone.

`abc --demo` (`uv run abc --demo` in a clone) plays a built-in script instead of starting an agent: streaming replies, tool steps, an edit with its diff, a command approval, a plan approval, the slash menu, the model picker and background task rows. It spends no quota. Type anything and press Enter to play the next part of the script.

| Option | What it does |
|---|---|
| `"MESSAGE"` | A message to send as soon as the session is open, as if you typed it. In a reopened session it goes after the earlier conversation is shown. If the session does not start, ends before the message goes, or `-c` finds no session to reopen and a new one opens instead, it stays in the prompt box, unsent |
| `--orchestrator NAME` | The agent to talk to: `claude`, `codex`, `nvidia`, `openrouter` or `agy`. Without it, the default agent saved with `/config`, else `claude` |
| `--model M`, `--effort E` | The model and reasoning effort to start with. Without them, the ones saved for the agent with `/config`, else the agent's own |
| `--mode MODE`, `--permission-mode MODE` | The permission mode to start in (two names for one option). Without it, the one saved for the agent with `/config`, else the agent's own |
| `-c`, `--continue` | Reopen the last session. Where abc sees that the folder has none, a new session starts, one line says so, and a message given with it waits in the prompt box; on Claude Code, when abc cannot tell, Claude Code's own `--continue` decides (see Known limits) |
| `-r ID`, `--resume ID` | Reopen the session with this id. The word right after `-r` is always read as the id, so `abc -r "fix the tests"` looks for a session called that: put a message before `-r`, or after `-r ID`. An empty id is refused |
| `-r` with no id | Pick a saved session of this folder from a list, as `/resume` does (Codex, NVIDIA and agy). On Claude Code the list comes before the session starts, from Claude Code's own saved sessions of this folder (its newest 50, named by their title or first message): Enter starts Claude Code in the one picked, Esc starts a new session, and a session a bridge job is running in is refused with one line. A message given with it is left in the prompt box, unsent, so it never goes to a session you did not choose; to give one after `-r`, put `--` between them: `abc -r -- "fix the tests"`. Where abc has no list of the agent's sessions, one line says so and the session is a new one. `-r` with no id and `-c` together are refused |
| `--dangerously-skip-permissions` | Let the agent act without asking |
| `--chrome` | Let the agent use the browser extension |
| `--claude-with PARTS` | Claude Code only, for this start: put back parts abc leaves out of Claude Code's start, as a comma list of `connectors`, `workflow`, `scheduling`, `findings`, `subagent-adviser`, `skills`; `all` starts Claude Code as it starts by itself, `none` leaves them all out. It takes the place of the `claude_start` setting (see [The small start](#the-small-start-claude-code) below) |
| `--codex-results short\|whole` | Codex only, for this start: `short` saves a big command result outside the conversation and gives the model a short version, `whole` gives it whole. It takes the place of the `codex_results` setting (see [Big results outside the conversation](#big-results-outside-the-conversation-codex) below) |
| `--claude-results short\|whole` | Claude Code only, for this start: the same as `--codex-results`, for Claude Code's shell results. It takes the place of the `claude_results` setting (see [Big results outside the conversation](#big-results-outside-the-conversation-claude-code) below) |
| `--claude-tools on\|off`, `--codex-tools on\|off` | For this start: `on` gives the session abc's tool server (a trial, off by default), `off` sends nothing of it. They take the place of the `claude_tools` and `codex_tools` settings (see [abc's tool server](#abcs-tool-server) below) |
| `--tracing on\|off` | For this start: `off` records nothing new in abc's own record, `on` (the default) records once its table is made. It takes the place of the `tracing` setting (see [abc's record](#abcs-record-tracing-and-abc-migrate) below) |
| `--record on\|off` | For this start: `off` writes nothing new to abc's work record, `on` (the default) writes it once `record.db` is made. It takes the place of the `record` setting (see [abc's work record](#abcs-work-record-and-abc-recall) below) |
| `--carry-on [ID]` | Start a new session that carries on a conversation of abc's work record: its id or one of its sessions' ids, as `abc record` lists them; with no id, the one last used in this folder that has something on record. A word right after `--carry-on` is read as the id, so put the message before it. Claude Code, Codex and agy, in the window and with `-p` (see [Carrying a conversation on](#carrying-a-conversation-on) below) |
| `--record-share on\|off` | For this start: `on` (the default) lets the sub-agents of the conversation look its work record up with `abc recall`, `off` tells no sub-agent and gives a sub-agent's `abc recall` nothing. It takes the place of the `record_share` setting (see [abc's work record](#abcs-work-record-and-abc-recall) below) |
| `--fresh-start on\|off\|warm` | Claude Code only, for this start: `on` (the default) lets abc start a long conversation's session again from a short handover after a gap of an hour or more, `warm` also in a long conversation with no gap, `off` never does. It takes the place of the `fresh_start` setting (see [The fresh start](#the-fresh-start-claude-code) below) |
| `--demo` | Play the built-in script |
| `-p`, `--print` | No screen: send the message, wait for the run to end, print the agent's answer and exit (see [Print mode](#print-mode)). On Claude Code and agy the agent acts without asking unless `--mode` is given; Codex and NVIDIA start in `workspace`, as abc does |
| `--output-format text\|json` | With `-p`: the answer as text (the default), or one JSON object |
| `--verbose` | With `-p`: one line on stderr for each step: a command as `$ command`, a tool call by its name, a file edit by its path, a task's start and end, a notice, the end of a turn |
| `-v`, `--version` | Print abc's version and exit |

## Using the window

### Keys in the prompt

In the app, Enter sends; Shift+Enter, Ctrl+J or a backslash before Enter adds a line. Esc closes a menu or interrupts the agent, Shift+Tab or Alt+M changes the permission mode, Alt+P picks the model and the agent, Ctrl+O shows every step in full, Ctrl+End jumps to the newest text, and Ctrl+C copies a selection or, pressed twice, exits. Type `/` for the command menu, and `/help` for the full list. `/config` turns on vim keys in the prompt (see [Vim mode](#vim-mode)). The prompt history is kept in `chat/history.jsonl` under the state folder.

More keys in the prompt:

| Key | What it does |
|---|---|
| `!command` | Runs the command at once in the session's folder, in PowerShell on Windows and your shell elsewhere, with no agent asked. Its output shows in the conversation and goes to the agent with your next message (the first and last 10,000 characters of a longer one). Esc stops it, and so does a limit of two minutes. |
| `@` | Lists the folder's files as you type a name. Enter or Tab puts the path in your message. |
| `?` in an empty prompt | Shows the shortcuts. |
| Right arrow or Tab, in an empty prompt | Fills in the dim guess of your next message, when the guess is on. It is off until you turn on `/config`, row `Next-message guess`: Claude Code then makes it after each reply with a small extra request of the same plan; typing anything else leaves it out. On Codex, agy and NVIDIA it is off until you turn on the row `Next-message guess by NVIDIA`: abc then sends your last message and the end of each reply to a free NVIDIA model (with your NVIDIA key set, as for the `nvidia` route) and shows its guess the same way. |
| Ctrl+Enter, or Ctrl+X then Ctrl+S | Sends what waits, and what you have typed, right away. On Claude Code a running command or sub-agent goes on in the background and Claude reads the message at once, where with Enter it waits for the running tool calls to end; a message Enter has already sent into the turn is not hurried by Ctrl+Enter in an empty prompt. On Codex, agy and NVIDIA Enter already sends into the running turn. Use the two-key form in a terminal that sends Ctrl+Enter as a plain Enter or a new line (Windows Terminal before 1.25). |
| A click | On a sub-agent's row opens it. On an answer, a suggestion or a row of a list takes it. In the model picker the first click selects and the second picks. On a folded line or a step shows or hides its detail. |
| Ctrl+R | Searches your earlier messages. Ctrl+R again moves to the next match, Enter takes it into the prompt, Esc goes back to what you had typed. |
| Esc twice | Clears the prompt; Up brings the text back. Not with vim mode on. |

Reads and searches one after another share one line ("Read 2 files, searched for 1 pattern · 1 failed"); a click opens it. A command and an edit have a row of their own. A turn of a second or more closes with a line saying how long it took. Esc closes what `/help`, `/status`, `/usage` or `/mcp` shows. A web link shows its address, for the terminal to open.

### Commands

Commands that work with every agent:

| Command | What it does |
|---|---|
| `/status` | One block about the session: the agent and its version, the session id, the session's name when it has one, the folder, the model, effort and mode, the context used and left, the usage limits the agent has reported, and how many MCP servers it has. It asks the agent nothing, so it shows what the footer already knows. |
| `/usage` | One block about what the session has used, with the limits read from the agent now: the context used and left, each limit window with a bar, how much of it is used, when it resets (in your local time, with the date when it is not today) and its status when the agent gives one, the last turn's tokens, and the session's cost so far when the agent reports one. A limit with a long name has its name on one line and its figures under it. The bar is empty only at nothing used and full only at nothing left. Under it, the other plans: what is left of each, whichever agent you are using. It shows at once and fills in as the answers come. Once the session has ended it shows what abc knew of its own agent and reads only the plans. See below for what each agent reports. |
| `/mcp` | The session's MCP servers and the state of each, or one line when there are none. |
| `/fast` | The agent's own faster tier, on or off for this session, where the agent offers one (see below). |
| `/rc [name]` | Puts this chat on your phone, through Discord; `/rc off` takes it off and deletes its thread there ([From your phone](#from-your-phone-discord)). |
| `/update` or `/install` | Installs the newer Claude Code or Codex abc found, once this window has closed. `/update always` does it unasked from then on, `/update ask` goes back to saying so first, `/update off` stops looking. Antigravity updates itself. |
| `/private` | Keeps your keys and passwords for your agents' commands, without the agent seeing them ([Keys](#keys-for-your-agents-commands-private-and-abc-key)). Tab there opens a chat with a model on this PC, for what should not leave it ([The private chat](#the-private-chat)). |
| `/run` | Goes through the stages a folder lists in its `abc.md` ([Work in stages](#work-in-stages-abcmd-and-run)). In a folder without one, `/run` is the agent's own command, where it has one. |
| `/ask QUESTION @file` | Asks four free models of different makers the same question and shows their answers side by side ([Other opinions](#other-opinions-ask-and-abc-ask)). |
| `/jobs` | Which model each kind of sub-agent job goes to. `/jobs KIND MODEL` gives a kind of job a model of your choice, with a level if you like: `/jobs edit terra medium` puts jobs of the kind `edit` on Terra at medium. `/jobs edit auto` gives the choice back to abc. `/jobs avoid luna` keeps every job off Luna unless you name it, and `/jobs allow luna` ends that. Under the list, once jobs have run: how each model did so far. |
| `/model`, `/effort`, `/mode` | A picker, or the value given after the command. |
| `/tasks` | Puts the keyboard on the sub-agent rows (see below). |
| `/clear`, `/help`, `/exit` | Clears the screen (with Claude Code, its conversation too; with Codex, starts a fresh session, see [Codex: sessions](#codex-sessions)), lists the shortcuts and commands, leaves abc. |

With Claude Code, its own commands (`/compact`, `/context` and the others its menu lists) are sent to Claude Code, as before; `/status`, `/mcp` and `/usage` are abc's.

### What `/usage` reads from each agent

- **Claude Code.** abc asks Claude Code for its usage. The limits are the 5-hour session, the week for all models, and a week for one model when the plan has one ("Week, Opus"). Claude Code also sends a window by itself during a turn, and abc keeps it.
- **Codex.** abc asks Codex for its rate limits: the 5-hour window and the week, each labelled by the length Codex reports for it, and any further limit Codex lists under another name. With an API key Codex reports none, and `/usage` says none are reported.
- **NVIDIA.** NVIDIA reports no limits, and `/usage` says so. The context is shown as before.
- **OpenRouter.** abc reads the key and shows today's free requests as one limit that ends at 00:00 UTC: the share used, then the counts, for example "44 of 1000 used, 956 left". When the key cannot be read, or its credit limit is not 0, one line says so.
- **agy.** agy reports its limits only through its own command, so abc runs `agy usage --json` in the background, with the same agy and environment as the session. It takes some seconds. Each limit agy names is one line, under agy's names for its group and for the limit (`Gemini Models: Weekly Limit`). The read is of the account agy itself is signed in to: `agy usage` takes no folder to read from, and a session started with `--gemini-dir` gets one line saying whose limits these are. If agy does not answer within 30 seconds, abc ends it and says the limits were not read.

**The other plans** are read by the bridge's own reader, the one the picks of a model for a job go by, and only when you type `/usage`. Each shows the figure kept from the last read, with its age, until its new one is in; agy takes the longest. A plan whose agent is not installed or not signed in has one line that says so, and one that could not be read now keeps its last figure and says why. Claude Code does not say which of the two it is when it has no figure: "not signed in, or a plan that reports none". A plan with no 5-hour limit, as Claude's largest has none, shows its week alone.

The limits belong to the account, not the session: `/clear` and `/resume` keep them, and a read still on its way goes on. The last turn's tokens and the cost belong to the session and are cleared by a switch. A second `/usage` while the limits are still being read says so, and both fill in when the answer comes. On Codex and NVIDIA the last turn's tokens are the whole turn's, every model request in it counted; a command that ran no model leaves them as they were.

### When a limit stops the conversation

- **The 5-hour limit.** abc asks the plan when it resets, shows "Resuming at 14:30 · esc to cancel" above the prompt, and then sends "continue" itself, once, into the conversation as it is, however long the wait was. When the limit stops it again and you have written nothing in between, abc asks you. The wait is lost when you close the window or the PC is shut down; a PC that slept goes on soon after it wakes.
- **The week's limit.** abc asks: carry on when it resets, or stay stopped.
- **Meanwhile** abc sends nothing by itself. A message you queued, and the news of a job that ended, go after "continue". A message you send ends the wait: what you had queued goes first, then it. Ctrl+Enter on an empty prompt sends what is queued. A move to another agent ends the wait too and takes the queue along, and another model of the same agent is judged by its own plan. Esc, or no to the question, puts what was queued back in the prompt.
- **When the plan does not say** which limit it was, or when it resets, abc says so and does not carry on.
- **Only the conversation is carried on.** A job started with `abc agent` that its plan refused ends there, and for the next hour abc picks a model of another plan for the jobs that name none, as the bridge does. When no other plan can take the job, the one that refused is tried again.

### The faster tier: /fast

Some agents offer a faster service tier that uses more of your quota. `/fast` turns it on or off for the session: `/fast` alone switches it, `/fast on` and `/fast off` set it. abc offers it only where the session says it exists, and in the agent's own words: one line says it is on, with the agent's own description of what it costs ("Fast is on: 2x speed, increased usage."), or that it is off. While it is on, the bottom line shows its name, dim, beside the model, and `/status` has a row for it. It counts from the agent's next step or turn, as the agent applies it, and works while a turn runs. In a session that offers none, `/fast` says "This session has no faster tier." and does nothing.

It is never saved. `/config` has no row for it, and every session starts with the tier the agent gives it, which is off unless the agent has it on itself. This is on purpose: it costs more quota, so you ask for it each session. `/clear` and `/resume` take what the new session reports; nothing is carried over.

- **Codex.** Each model lists its own tiers. abc offers the first one the model in force lists, under Codex's name for it ("Fast") and with Codex's description, which differs by model ("2x speed, increased usage", "1.5x speed"). Switching to a model that lists another description, or none, updates the offer. If Codex runs the session on another service tier than that one (`service_tier = "flex"` in Codex's config), abc does not show it as fast: one line names the tier, `/fast on` replaces it, and `/fast off` leaves it alone. Under a model that lists no tier, a tier counts as fast only when another model offers it (one left on from before a model switch, which `/fast off` turns off); any other tier of Codex's is not shown as fast there, one line names it, and `/fast` says the model offers none. If Codex changes the tier by itself, abc shows it.
- **Claude Code.** Not offered. Claude Code's fast mode runs on usage credits bought apart, and Claude Code gives abc no way to read or set it. With Claude Code, `/fast` is abc's command, so Claude Code's own `/fast` cannot be sent from abc's screen.
- **NVIDIA**, **OpenRouter** and **agy.** None has a faster tier, and `/fast` says so.

### The model picker

The model picker has a column for each agent: Claude Code, Codex, Antigravity and the open models. Tab moves between agents, Up and Down between models, Left and Right change the effort, and typing searches. An agent's models show once abc has opened it on this machine (`chat/models.json` under the state folder). Picking another agent's model ends this session and opens one there, carried on as `--carry-on` does; what you had typed stays in the prompt. If abc was asking before the agent acted, the new session starts in a mode that asks too. It is refused, with one line, while a turn, a sub-agent or a bridge job is running.

abc keeps those lists current by itself: a few seconds after a window opens, and every four hours, it asks each agent on the PC what your plan offers now. No message is sent, so no plan is used. A line says when a model is new or gone, and the bridge tells the lead agent the same names the next time a session starts. Once a day it also looks whether Claude Code or Codex has a newer version.

### Images

Alt+V pastes the image in the clipboard into the prompt. Ctrl+V does the same where the terminal passes the key on (and pastes the text copied in abc itself when the clipboard holds no image or cannot be read); Windows Terminal keeps Ctrl+V for its own paste, so use Alt+V there. Pasting the path of an image file (`.png`, `.jpg`, `.jpeg`, `.gif` or `.webp`), or dragging the file into the terminal, attaches that file, sent as the kind of picture its first bytes say it is (a file whose bytes are no PNG, JPEG, GIF or WebP picture is refused with one line, whatever its name); with Windows' file manager, a copied image file is attached by Alt+V too. The image shows in the prompt as a mark, `[Image #1]`, `[Image #2]` and so on, where the cursor was. The mark goes with the text: the agent gets the text with its marks and the images in the order the marks stand, so you can write "compare [Image #1] with [Image #2]". Backspace right after a mark, or Delete right before one, removes the whole mark. A message of images alone is sent too. A message that waits (in the queue, going into a running turn, put back in the prompt) keeps its images, and so does one you recall with Up while the window is open, as long as the window still holds its image (see the limit of 20 below); the history on disk keeps only the text, so in a later window a mark is plain text (a window numbers its images after the marks in the history it loaded). One image can be at most 5 MiB and a message's images 20 MiB together; a larger one is refused with one line saying its size and the limit, and nothing is resized. The window holds at most 20 images (60 MiB) at once for messages not yet sent. Claude Code, Codex and agy (when the agy you run offers images) take images; on NVIDIA, or an agy without the offer, the key says the agent takes no images and a pasted path stays text. A reopened Codex session shows `[Image]` where an earlier message had a picture, or the message's own marks.

### The rows of sub-agents and background tasks

Sub-agents and other background tasks are listed under the footer while they run, each with the name it was given, its backend, how long it has run and what it is doing.

- An ended task shows `✓ done` (or how it failed) and its row leaves after 5 seconds.
- Ctrl+T, or `/tasks`, puts the keyboard on the list and shows the ended tasks again. Up and Down move, Esc goes back to the prompt.
- Enter opens the sub-agent: its transcript takes the place of the conversation and grows while the job runs. The prompt, an approval and the footer stay where they are. Esc goes back to the conversation and does not interrupt the agent. Sending a message goes back too.
- `x` stops the task. For a bridge job this cancels the job.

A bridge job's transcript is read from the job's stream log under the state folder, so the app and the bridge it talks to must use the same `AGENT_BRIDGE_STATE_DIR`. A log that already holds more than 500 events opens on its newest part; `agent-bridge watch JOB_ID` prints all of it.

### Leaving abc, and coming back

When you leave abc after a session that had at least one turn, or one you reopened, it prints one line with the command that reopens it, such as `abc --orchestrator codex --resume <id>` (with Claude Code, `abc --resume <id>`). Run it in the folder you ran abc in; with Codex a session reopened from another folder works there from then on, as described above. Nothing is printed when the session never started or had no turn, since no recording showed such a session could be reopened.

### Settings and /config

abc keeps its own settings in `chat/config.json` in the bridge's state folder (`~/.agent-bridge/chat/config.json`, or under `AGENT_BRIDGE_STATE_DIR`). `/config` on the screen changes them; you do not need to edit the file. `/status` names the file.

- **What is saved.** The default agent, for each agent the model, the effort and the permission mode it starts with, the guess of your next message, vim mode, the theme, the scene and the working strip. The file can also hold `claude_start`, `codex_results`, `claude_results`, `claude_tools`, `codex_tools`, `tracing`, `record`, `fresh_start` and `record_share`, which `/config` has no row for (see [The small start](#the-small-start-claude-code) and [Big results outside the conversation](#big-results-outside-the-conversation-codex) below).
- **The order.** Each start value comes from its flag first, then from the settings file, then from the agent's own default. A flag always wins and is never saved. The saved model and effort are for a new session: abc does not apply them to one that is reopened (`--resume ID`, `--continue`, or one picked with `-r`), which opens as the agent reopens it, as with `/resume` (Codex goes on with the model and effort the session had). The saved mode still counts, since the mode belongs to the window.
- **`/config`.** It opens a list with one row per setting and its saved value: `Agent abc starts with`, then `Model`, `Effort` and `Permission mode` for the agent of this window, then `Next-message guess` (on the other agents than Claude Code, `Next-message guess by NVIDIA`), `Vim keys`, `Theme`, `Scene` and `Working strip`. Enter on a row shows its choices; Enter on a choice saves it and goes back to the list. `No saved default` removes the saved value. Esc goes back one level, then closes the list. Another agent's saved values are changed in a window of that agent. It works while the agent works.
- **When it counts.** The theme, the scene, the strip and vim mode change the window at once; the rest counts from the next start. `/model`, `/effort` and `/mode` change the running session.
- **A mode that asks nothing is never saved.** `/config` does not offer `bypassPermissions` on Claude Code or `full-access` on Codex and NVIDIA. If the file holds one anyway, abc leaves it out with one line. Use `--dangerously-skip-permissions` for one start. The same goes for those names in another case or punctuation (`BYPASSPERMISSIONS`, `full_access`), and a saved mode with a space or any character that is not part of a plain id is left out as a value abc cannot read. For agy, whose modes are the ones its session lists, only `default`, `accept-edits`, `auto` and `plan` are saved or started from the file: any other mode saved for agy is left out with one line, and is still there with `--mode` or in the window. Saving a model also removes a saved effort that model does not have, with one line.
- **A saved value the agent refuses.** If the session does not start with saved values, abc starts it once more without them, and one line names what was left out. A message given on the command line goes to that second start; one given with `-r` stays in the prompt box, unsent, as it does on the first. Claude Code and Codex start a session with a model they do not have and refuse the first turn; agy starts on its own model and says so. Either way one line says the model, effort or mode came from the settings file. A saved mode the agent refuses once the session is open works as a typed `--mode` does (agy holds messages until you pick a mode).
- **An agent you chose that does not start.** When you chose the agent (`--orchestrator`, the saved default agent, a pick in the model picker) or the start is tied to it (`-r`, `-c`, `--carry-on`, a typed `--model`, `--effort` or `--mode`), abc does not start another agent by itself. In the window the failure is shown and the model picker opens on the other agents: a pick starts that agent and model, Esc stays. With `-p`, abc prints the problem, for a saved default agent one line naming it and the settings file, and one line naming the other agents and `--orchestrator NAME`, and exits 1.
- **abc's own default that does not start.** With no `--orchestrator`, no default agent saved and nothing tying the start to Claude Code, abc starts the next best agent: the others ranked as the bridge ranks models for a job (a build job of normal size, by the public scores and what is left of each plan), those it ranks none of after them, and an agent set up to bill by use never. One line says which agent did not start and why, which one abc started instead and why, and that `/model` picks another. A message given on the command line waits in the prompt box, unsent. If that agent fails too, abc goes on down the list; when none starts the window says so, and `abc -p` says it on the terminal and exits 1. The agent started takes its own saved model, effort and mode, not those of the one that failed.
- **A file abc cannot read.** abc starts with its own defaults and says once what it left out, on the terminal and on the screen. The file is not changed until you save a setting. If the whole file could not be read, abc keeps it as `config.json.bad` and writes a new one. If the file cannot be written, the setting holds for that window only.
- **Two windows.** A save changes only the one setting, so a setting another window saved stays, also when both save at the same moment (a save holds `config.json.lock` beside the file for as long as it takes).
- **The reopen line.** When a default agent is saved, the line printed at exit always names the agent with `--orchestrator`.

### Vim mode

Turn it on with `/config`, row `Vim keys`. It is off until you do. With it on, the prompt box starts in insert mode and types as it always does. Esc goes to normal mode, and `i`, `a`, `o` and the other insert keys go back. The bottom line shows the mode where `? for shortcuts` was, after the permission mode when one is shown: `-- INSERT --`, `-- NORMAL --`, `-- VISUAL --` or `-- VISUAL LINE --`, with a half-typed command after it (`-- NORMAL -- 2d`). On a narrow window the mode line is cut first.

- **Keys.** In normal and visual mode: the motions `h j k l`, space, backspace, the arrows, `w b e W B E`, `0 ^ $`, Home, End, `gg`, `G`, `f F t T ; ,` and `%`; the operators `d c y > <` with any motion or text object and counts on either side; `x X r s S D C Y p P J ~ u` and `.`; `i I a A o O v V`, and a count before `v` or `V`. In a visual mode: the motions and text objects, `o` and `O`, and `d x Delete X D c s C S y Y r J ~ u U > < p P`. The text objects are `iw aw iW aW i" a" i' a'` and the bracket objects `i( a( i) a) ib ab i[ a[ i] a] i{ a{ i} a} iB aB`.
- **Undo.** `u` takes back one command, or one stretch of typing from the key that began it to Esc; Ctrl+R does it again.
- **Not there.** One unnamed register: no named registers, no `:` commands, no search, no block visual.
- **Where it differs from vim, on purpose.** `k` or Up on the first line, and `j` or Down on the last, show the earlier or later prompt from the history, and you stay in normal mode. Enter sends in every mode, cancels a half-typed command, and leaves the box empty in insert mode. Esc in normal mode with nothing pending does what it does without vim mode (closes a menu, stops the agent). Space and backspace move as `l` and `h` only. `>` and `<` indent by two spaces; `r` then Tab still puts a real tab. `p` or `P` in a visual mode with nothing yanked rings the bell and changes nothing, where vim deletes the selection.
- **Esc order.** An open menu, picker or request takes Esc first, and the mode does not change. Then vim: insert mode goes to normal mode, and a half-typed command, a count or a selection is cancelled. Only after that does Esc stop the agent.
- **The Esc hints.** While the next Esc is vim's (insert mode, a visual mode, a half-typed command), the running turn's line says `esc esc to interrupt` and an open sub-agent's line `esc esc to go back`; in normal mode with nothing pending they say `esc` once. On the task list Esc always goes back at once, so its line says `esc back`.
- **Other keys.** Shift+Tab, Alt+M, Alt+P, Ctrl+C, Ctrl+O, Ctrl+T, Ctrl+End, Page Up and Page Down work in every mode. So do the box's own keys that only move: Ctrl+Left, Ctrl+Right, Ctrl+A and Ctrl+E (out of insert mode they leave you in normal mode where the cursor went). The box's own keys that edit or select (Ctrl+U, Ctrl+K, Ctrl+W, Shift+Enter, Ctrl+J, Shift with an arrow, Home or End and the like) work in insert mode only: in normal and visual mode they ring the bell and change nothing. `/` and `?` in normal mode open nothing.
- **The mouse and the box's own selection.** In insert mode they work as without vim mode, and the vim keys act on the cursor, not on that selection. In normal and visual mode a click or a drag only moves the cursor: a visual selection ends, and you are in normal mode where the cursor went. Ctrl+C with a visual selection copies it, and the selection stays.
- **A paste.** A paste goes in at the cursor, and the box is in insert mode after it, in whatever mode it came. That goes for the text copied in abc that Ctrl+V pastes, too.
- **Image marks.** In insert mode Backspace right after a mark, and Delete right before one, take the whole mark out, as without vim mode; `.` does not repeat that. In normal and visual mode the keys work on characters, as in vim: `x`, Delete, `dw` and the like can cut into a mark. What is left of it is plain text and its image is not sent; `u` brings the mark back, with its image.
- **When abc fills the box.** A prompt from the history keeps the mode you were in. A queued message brought back keeps the mode the box is in. A message that could not be sent comes back in the mode it was sent from. Each time the undo history and anything half-typed go.

### Themes

Each theme has a page colour of its own, which abc paints over your terminal's background, so both read in any terminal:

- **Dark**, the default: light text on a dark page.
- **Light**: dark text on a white page.

The narrow edge some terminals keep around the window stays in the terminal's own colour, and a see-through terminal is not see-through where abc draws.

Pick one with `/config`, row `Theme`. Enter on a theme saves it and puts it on at once, over everything already in the window. `No saved default` goes back to dark. If the settings file names a theme abc does not have, abc says so in one line and uses dark.

### Scenes

A new window opens on a small moving landscape, drawn in pixels in the terminal's own text, above the header. Each scene
also brings its own colours for the screen, over the dark or light theme, the prompt's rules and the cursor in its main colour, its small picture in the header in place of
abc's mark, its glyphs on the working line, and a strip of its colours along the prompt's top edge while abc
works.

- **Picking one.** `/config`, row `Scene`. `Random`, the default, shows another scene each time abc opens; one that follows the time of day comes in the picture of that hour. `Auto` follows the time of day as the window opens: blossom by
  a river from 6 in the morning, the meadow at sunset from 5 in the afternoon, the Milky Way from 8 at night. `Snow cabin` and `Desert`
  follow it too, each with its own pictures: the cabin at dawn from 6, by day from 9 and under the moon from 6 in the
  evening; the desert by day from 7, at twilight from 5 in the afternoon and at night from 8. The others are one
  picture each: blossom, meadow and Milky Way in three colours each, a lighthouse, an aurora over a fjord, a rainy city
  street, an alien world, fireflies in a wood and a deer in mist. `Off` keeps abc's mark and the theme's own colours, with no scene. Enter on a scene saves it and
  puts its colours on at once. A saved scene abc does not have gets one line, and a random one is shown.
- **When it plays.** The scene moves until the first key, the first message, a turn, `/clear` or a reopened
  conversation, and then stays as a still picture that scrolls up with the conversation. Each frame writes only the cells that
  change.
- **How wide.** The scene runs the window's full width. Each is 240 columns: the picture in the middle and the
  landscape carried on to each side. A narrower window shows it cut around its subject; a wider one shows it whole
  in the middle and carries it on, turned round, to the edges.
- **When there is none.** A window narrower than 58 columns or shorter than 32 rows as it opens gets no scene. It is drawn in 24-bit colour, which
  the terminal has to have: in one that has not, pick `Off`. The header's
  picture and the colours are there in all of these.
- **The working strip.** `/config`, row `Working strip`, turns it on or off. It is on by default. With the scene `Off` there
  is no strip.

## What the agents can use

### abc's own sub-agents: `abc agent`

In abc's window the agent you talk to can give work to another agent, on any plan you have, by a command in its own shell. abc starts the job itself, on a live session; the bridge and MCP have no part in it. The agent is told of the command in a few lines at its start.

- **The commands.** `abc agent start --kind KIND --size small|normal|large --name NAME --files PATH... --brief "..."`, then `list`, `read ID`, `tell ID --text "..."` and `stop ID`. `--files` takes files, folders, a part of a file (`PATH:START-END`) and patterns (`src/*.py`).
- **Which model.** abc picks it in code, from the kind and size of the job, the public scores and what is left of each plan, its week and its five hours (`/jobs` shows and changes it). Of the models that are good enough and cost about the same, the best one gets the job. Low effort is picked only for looking things up and reading.
- **The agent's own choice.** The agent you talk to may choose the model itself with `--model NAME --why REASON`; the job's row then shows the reason. For a model it says you named, the row says that too, so you can see it if you did not. `abc agent models` gives it a list to choose from: each model with what it is good for, where it is weak, how it scores and what it takes of its plan, and what is left of the plan. What you said comes first: a model you named, then your choice in `/jobs`, then the agent's. It cannot choose a model you avoid, or one on a plan that is all but used up.
- **How they did.** abc counts, for each kind of job and each model, how many jobs were done, failed or were stopped, how many were given more to do afterwards, and their tokens without those from the cache. `/jobs` shows it, with the bridge's jobs for which it picked the model. The counts stay on your PC and do not change what is picked. For abc's own jobs they are part of [abc's record](#abcs-record-tracing-and-abc-migrate): there are none before `abc migrate --apply`, nor with `tracing` off.
- **How much work.** abc counts the files before it starts. Over 15,000 lines it refuses and gives a split into smaller jobs, unless `--whole` is given.
- **What you see.** Each job has a row under the prompt with its model, its time and its latest step. Ctrl+T goes to the rows and Enter opens a job's whole conversation; what you write there goes to that job, into its running turn where its agent can take it, else as its next message. The agent that started it is told when it ends.
- **What it may do.** A job reads only, unless it was started with `--mode edit`; then what its agent asks is asked of you. One job at a time edits a folder, and four run at once; the others wait.
- **What it read.** With its answer comes a line that says how much of the files it was given came up in what its tools showed it, and which parts did not. It is counted from the tools' own output, not from what the job says.

### Work in stages: `abc.md` and `/run`

Work that is done in the same steps each time can be written down once and run from end to end. `abc.md` at the top of a folder lists the stages, each in a folder of its own:

```
# Weekly report
1. collect/: run `python fetch.py`
2. sort/: read, small
3. report/: writing, check, stop for me
```

Type `/run` in the window, or `abc run` in a terminal.

**A stage is one of two things.** After `run` comes a command, which abc starts itself, with no model. Anything else is an agent's work: a kind of job (`look-up`, `read`, `edit`, `writing`, `build`, `review`, `hard`), with a size (`small`, `normal`, `large`) or `model NAME` if you like. abc picks the model as it does for sub-agents. Three more words:

- `stop` (or `stop for me`): abc waits for you after this stage, on every run.
- `check`: a second agent, which only reads, holds the result against the contract.
- After a command, `with NAME` gives it a key you keep with `/private`, and `from the top` starts it in the folder of `abc.md` instead of the stage's own.

**The contract.** Each agent's stage has a `STAGE.md` in its folder. A command's stage may have one. Write it as you like; abc itself reads three headings:

```
Write one page on what changed this week, for a reader with two minutes.

## What comes in
- `../sort/sorted.csv`

## What goes out
- `report.md`

## Done when
- run `python check.py`
```

- **What comes in** (or Inputs): files, folders or patterns in backticks, seen from the stage's folder. They must be there before the stage starts. The agent reads them without asking you. Those that are not text, such as a spreadsheet or a picture, are named to it as well; one that may hold secrets, such as `.env`, is not.
- **What goes out** (or Outputs): the same. Each must have been written in this run. An agent writes only in its own stage's folder.
- **Done when** (or Check): commands that must pass, each as run `COMMAND`.

Each agent starts fresh. It gets its own contract and the files that come in, and nothing of the other stages.

**What abc checks.** It does not take the agent's word. It looks for the files, runs the commands and, with `check`, asks the second agent. What is wrong goes back to the same agent once. If it is still wrong, abc shows it to you and asks. An agent that changes its own contract, or a file its check runs, has failed.

**When you are asked.** Before the first run abc shows every command and asks. After that it asks only about commands that are new or changed, and when a file that an agent's check runs has changed. The first time a stage is run it waits for you when the stage is done, and later only where the map says `stop`. You can edit what a stage made before you go on: the next stage reads what is there.

**Going on.** A run that ended early goes on where it was. Stages that are done are skipped as long as nothing they were made from has changed. If a stage was cut off while it ran, abc asks before it runs it again, as it cannot know what the stage had done by then. After a finished run, `/run` starts from the beginning.

| | |
|---|---|
| `/run look` | reads the map and all contracts, says what is wrong or still to do, and runs nothing |
| `/run from 2`, `/run from sort` | from this stage on, done or not |
| `/run only 2` | only this stage |
| `/run anew` | from the beginning, whatever is done |
| `/run stop` | stops the run that is at work; `x` on its row does the same |
| `/run weekly` | the map in the folder `weekly`; the words above may follow |

`abc run` takes the same words but `stop` (there it is Ctrl+C), and a folder anywhere on this PC; the window runs only a map in its own folder or below. Where nobody can answer, as in a scheduled task, a run ends at the first question and says so. Its exit code is 0 when it is done, 1 when something failed, 3 when it waits for you and 4 when you stopped it.

How far a run came is kept in `.abc-run/` beside `abc.md`, out of Git, with what each command printed.

### Skills: `abc skill`

A skill is a folder with a `SKILL.md`: instructions for one kind of work, such as making a PowerPoint file. Claude Code finds and uses your skills by itself. In abc, the other agents and the sub-agents started with `abc agent` can use them too.

**Which skills.** The ones in `~/.claude/skills` and `~/.agents/skills`, the ones of plugins you turned on in Claude Code, and four from your claude.ai account that make documents: `docx`, `pdf`, `pptx` and `xlsx`. Run `abc skill` in a terminal to see the list. These are not offered to the other agents:

- a skill you turned off in Claude Code (`skillOverrides`)
- a skill whose header has `allowed-tools`, `context`, `agent` or `hooks`, because only Claude Code can carry those settings out
- `bridge-routing`, because it teaches the bridge's tools, and in abc's window `abc agent` does that work

**How each agent uses them.**

| Agent | How it finds and opens a skill |
|---|---|
| Codex, agy | They read some skill folders by themselves. At the start of a conversation abc adds one line for each skill they would miss. When a task fits one, the agent runs `abc skill NAME`, which prints the whole skill and the folder its files are in |
| NVIDIA, OpenRouter | The same, but abc's list replaces the one Codex would send, and it includes the project's own skills in `.agents/skills`. These models rarely open a skill by themselves, so name the one you want, as in "use the pptx skill" or `/pptx`. abc then sends the skill's whole text with your message and says so in a line |
| Claude Code | It starts skills as it always does. abc only makes the list it carries shorter (see below) |
| Sub-agents | The same as the agent they run on. When a sub-agent that only reads asks to run a command, abc refuses it, except for `abc skill NAME` by itself |

abc lets `abc skill NAME` run without asking you when it is the whole command, because it only prints text. In print mode (`abc -p`) abc does not tell the other agents about its list, so they have only the skills they find by themselves.

**Skills that only you start.** A skill marked `disable-model-invocation`, or `user-invocable-only` in Claude Code's settings, is not shown to the agent. Ask for it by name and the agent can open it.

**Claude Code's shorter list.** Claude Code sends the description of every skill with each conversation. abc shortens that list, depending on the model the chat starts on:

- **Opus:** each description is cut to 110 characters. The first call is about 5,300 tokens smaller.
- **Any other model:** the descriptions stay whole, because smaller models pick worse from short ones. Instead, 13 skills that make no sense in abc's window leave the list, such as phone widgets, screen control and `loop`. The first call is about 2,900 tokens smaller, and you can still start those skills by typing their names.
- **No model named** in abc or in your Claude Code settings: the chat is treated as not Opus.
- **On every model**, `bridge-routing` leaves the list in the window. In print mode it stays.

Your own Claude Code settings win: what you set in `skillOverrides` stays, and if you set `skillListingMaxDescChars` yourself, abc leaves the list alone. To get Claude Code's whole list back, start with `--claude-with skills` or set `"skills": true` in `claude_start`.

**When you add a skill.** A conversation keeps the list it started with, also after you reopen it, so a new skill shows up in the next new conversation. The one exception is `abc -c` on Claude Code, which takes the current list.

**One folder for every agent.** Put a new skill in `~/.agents/skills`. Codex reads that folder by itself, and abc gives its other agents what is in it. Claude Code reads only its own folder, also in abc's window, and agy outside abc reads only its own. `abc link-skills` shows which skills those two miss and, after you say yes, adds a link to each in their folders (a junction on Windows). It replaces, moves and deletes nothing: when something else has that name there, it stays, and the command says so. `--yes` does not ask. `abc doctor` tells you when links are missing. An agent cannot run this command without asking you, unless you let it act without asking.

### Web pages and documents: `abc page`

The agent in abc's window reads a web page, a PDF, a Word file or a long text with `abc page SOURCE "what you want to know"`. It gets the passages that answer, each with its place, in place of the whole text. `--outline` gives the headings and `--lines START-END` any lines. abc fetches the page itself, finds the passages without a model, and keeps the text in its state folder for 7 days. It keeps the text of a PDF or a Word file in your folder the same way, as finding it takes seconds; at every look it still checks that the file may be read and uses the kept text only when the content is the same. Other files are read afresh and not kept. A page that refuses a plain fetch is asked of Firecrawl only when `FIRECRAWL_API_KEY` is set. A job started with `abc agent` can run it only when it edits, on Claude Code or agy; any other job whose brief names `abc page` is told to use its own web tools.

### MCP servers for every agent: `abc mcp` and `abc tool`

An MCP server is a program or an online service that gives an agent tools, such as a fitness log or an issue tracker. Without abc you set each one up, and sign in to it, in every agent. abc keeps one list, and every agent you talk to in its window can use what is in it.

**Setting one up.** You do this in a terminal:

```text
abc mcp add fitness https://example.com/mcp              an online service; abc offers the sign-in in your browser
abc mcp add --env TOKEN files npx -y some-mcp-server     a program; abc asks for TOKEN, and it does not show
abc mcp import                                           take over servers Claude Code, Codex or agy have, one by one
abc mcp                                                  the list, and the tools you always allow
abc mcp login fitness                                    sign in again
abc mcp helpers fitness                                  tick the tools that sub-agents may use without asking you
abc mcp ask fitness                                      ask again before each tool of it
abc mcp remove fitness                                   take it and its keys out
```

`--about "my fitness log"` before the name tells the agents what a server is for. `--header NAME` is for a service that gives you a key instead of a sign-in. A program starts in your home folder, not in the project's, so give it whole paths. Import leaves the agents' own settings as they are, and a service you signed in to there needs that once for abc too.

**How an agent uses it.** At the start of a conversation the agent is told in one line which servers it can reach through abc; those it has in its own settings are left out. It finds a tool with `abc tool find "words"`, reads what it takes with `abc tool show SERVER TOOL`, and uses it with `abc tool call SERVER TOOL name="value"`. abc's window makes the call, so the agent never sees a key. A long result is kept in a file for 30 days, and the agent reads it in parts; after `/clear` it can no longer ask for it.

**What you are asked.** Before a call you see the server, the tool and everything that is sent, on the screen and on your phone. You say yes once, for this chat, or always. abc asks this also when the agent acts without asking (`--dangerously-skip-permissions`), as such a tool can reach outside your PC. Before each call you no longer see, abc reads the tool anew, and the question comes back when the server has changed it. It goes when the agent's turn ends.

**Sub-agents** (`abc agent`) use the same servers, by rules of their own. `abc mcp helpers SERVER` shows a server's tools, and you tick those that every sub-agent may use without asking you. What you allowed the main agent does not count for them, nor the other way round.

- A sub-agent that only reads gets the ticked tools and no others. It is told that there are more, and nobody is asked.
- A sub-agent that edits asks you for any other tool, under its own name: once, for this sub-agent, or always, which ticks the tool.
- A tick ends when the server changes the tool. abc shows what a tool says of itself, and does not take a server's word that a tool only reads: that is yours to judge.
- The servers you set up in the agents themselves are not for sub-agents. Claude Code's and Codex's are off for them, and so are the connectors of your ChatGPT account (mail, Drive and the like). Antigravity has no such switch: there a sub-agent that only reads is refused them and one that edits asks you, unless your Antigravity settings allow the tool.

**Where the keys are.** In a file under the state folder (`chat/keys`) that only your Windows account can decrypt. abc renews a sign-in by itself. An address or an argument is kept readable, so do not put a key there: use `--header` or `--env`.

**What it does not do:**

- An agent can take a call's input from a file, but only from one in the project's folder that does not usually hold secrets.
- It works in abc's window, not with `abc -p`. It does not work for a sub-agent on NVIDIA or OpenRouter that only reads: its sandbox lets it neither reach the window nor write a request.
- macOS and Linux have no key store in abc yet, so there only servers without a key or a sign-in work.
- A tool whose name has other characters than letters, digits and `_ . : / -`, those MCP names for it, is left out; `abc tool show SERVER` says how many are.
- "For this chat" ends with the conversation, and when you change the agent. A call whose turn or conversation ends before it is made is not made.
- Online servers of the older kind, which speak only SSE, are not supported.
- An agent that has a server in its own settings goes on using it there, with its own questions.
- An agent that may run any command on your PC runs as you. The question protects you from mistakes, not from a program that sets out to get round it.
- abc's work record leaves out turns that used mail, a calendar, Drive or a browser. For a server in this list it goes by the names of the server and the tool, so name a mail server so that it shows (`gmail`).

### Keys for your agents' commands: `/private` and `abc key`

Some commands need a secret: a token for an online service, or a password. If you paste one into the chat, it goes to the agent's provider and stays in the agent's own session files. `/private` keeps it out of both. The agent learns only the name of the key, and abc runs the command that needs it.

**Keeping one.** Type `/private` and paste `NAME=VALUE`, the lines of an `.env` file, or only the key, for which abc then asks a name. It shows as dots. The arrow keys and Delete take one out. In a terminal, `abc key add` does the same without a window.

**How an agent uses it.** Ask for the work and name the key: "check my open orders with SHOP_TOKEN". The agent sees the names with `abc key list` and runs a command with `abc key run --with SHOP_TOKEN -- python orders.py`. The program finds the key in its environment, as a variable of that name. The agent gets what the program prints, with `[SHOP_TOKEN]` wherever the key stood. When your message names a key you keep, abc adds a line for the agent that says how to use it: small models otherwise ask you for the key itself.

**What you are asked.** Before a command gets a key you see the whole command, its folder, the program that starts and the files the command names. You say yes once, for this chat, or always. The last two hold for that same command only. They end when the program or a file it names changes, and when you take the key out. abc asks this also when the agent acts without asking. Esc on a running turn ends a command that is still going. `abc key list` in a terminal shows what you always allow, and `abc key ask NAME` ends it for a key.

**Sub-agents.** One that edits can ask you for a command with a key, under its own name. One that only reads gets none.

**When an agent needs a key you have not kept.** It asks with `abc key need PAY_KEY --in .env.local --why "for the checkout page"`. You see which key, which file and what for, and paste the key on the same screen, as dots. abc writes that one line, with the comment behind it if there is one, and leaves every other line as it was. The agent hears that the key is there, and not what it is. Without `--in` the key goes into the encrypted store, and the agent uses it with `abc key run`. That is the safer of the two: an agent that opens a file can read the key in it. The question ends with the agent's turn, and the screen for the key closes with it.

abc refuses a few things there and says why: a paste that begins with another name than the one asked for, a file that got a value for that name while you were looking, and a value that programs read from an env file in different ways (a quote together with `$` or `\`, or a `\` at its end).

**What it does not do:**

- It cannot vouch for the program. One that gets a key can send it somewhere or write it to a file. Read the command before you say yes, and look at a script the agent has just written.
- "Always" watches the program and the files the command names, not what the program loads by itself. `npm run deploy` names no file, so a change to `package.json` goes unseen: say yes once to such a command.
- The key is blanked in what the program prints, also as hex, base64, JSON or in a web address. A program that prints only a part of it, or changes it in another way, gets past that. A value shorter than 6 characters is not blanked.
- A key you type into the ordinary prompt has gone to the agent. abc cannot take it back: make a new one at the service.
- abc runs the program without a shell, so `|`, `>` and `$NAME` do nothing. Where a command needs them, the agent has to name the shell: `bash -c '...'`.
- It works in abc's window on Windows. `abc -p`, macOS and Linux do not have it yet.


### The private chat

`/private`, then Tab: a chat with a model that runs on this PC, for what you would not send to a provider. Paste a page with keys on it and say "put the secret key into .env as STRIPE_KEY", ask what a letter says, or have it add up your costs.

**What it needs.** [Ollama](https://ollama.com/download), and the model once: `ollama pull qwen3.5:4b` (3.3 GB). abc starts it when you first open the chat, with a server of its own that only this PC can reach, and ends it when nothing was asked for five minutes, and with the window. It takes about 4.5 GB of memory meanwhile. On a PC without a graphics card the first answer begins about ten seconds after you send it, once the model has read its rules and what is in the folder. That takes about 40 seconds, and you can write in that time. Another of Ollama's models is set with `"private_model": "NAME"` in `chat/config.json`. A model that Ollama runs in its cloud is refused.

**What it knows from the start.** The files of the folder, the names of the variables in its env files and in Windows, and the names of the keys abc keeps. Names alone: a value it sees only when it reads a file or you write it.

**What it can do:**

- read and list files in this folder, `.env` included, and calculate;
- put a value into an env file, keep a key in the store of `/private`, set a Windows variable;
- change a piece of text in a file, or make a new file.

It cannot run a command, delete anything or go online. What you ask it to write, such as a letter, it answers in the chat: when your message names no file, abc turns its first try to make or change one back. Outside this folder it reaches only a file or a folder whose whole path, from the drive or `~` on, stands in what you wrote or pasted there. Git's own files and abc's folder are closed to it.

**You see each change first,** the old line and the new one, and nothing is written before your yes. A long value of yours is shown by its ends. A small model now and then copies a long key wrong or leaves out its end. So abc takes a value of eight characters or more for an env file, the store or Windows only when it stands whole and letter for letter in what you wrote or in a file that was read. One that stands only in a file is shown whole, with the name of the file: you did not write it, so look at it. In any other file, such as a JSON file, abc does not check a key this way: you see the text as it will be written. If the file changed while you looked, nothing is written. A yes counts only when you have stopped typing for a moment, so the message you are still writing answers nothing.

**abc checks the work, not another model.** After each change it reads the file, the store or the variable back and compares it with what you agreed to. Before that it refuses what a small model typically gets wrong: a value put into an env file in any way but as a whole line, a variable taken out that you did not name, a change that runs two words together, and one after which a JSON or TOML file could not be read. What no program can tell is whether it is the key you meant, so look at the name, the file and the ends of the value.

**What it is not.** It is a small model. It does well at finding, copying and placing things, and at short questions about a text. Give anything harder to your agent, without the secret. Check what it says about a long text: about 12,000 characters of a file is what it reads at once.

`/clear` there forgets the conversation. So does closing the window; abc keeps it nowhere.

### Other opinions: `/ask` and `abc ask`

One question goes to four free models of different makers at the same time. It is for "what did I miss": edge cases, gaps in a plan, questions for a test. It is not for finding out what is true.

**In the window:** `/ask Which cases does this parser miss? @src/parser.py`. A word that begins with `@` and names a file sends that file along. Each model has a row of its own, and its answer appears when it comes. Your agent gets all the answers with your next message, so you can go on with "which of these are real?". It is not woken before that.

**In a terminal:** `abc ask "Which cases does this parser miss?" --files src/parser.py`. An agent can use the same command. You then see the question and the files first, and say yes or no each time.

**Who is asked.** The free models on NVIDIA and OpenRouter for which you have a key. First those that answered a question of yours in the last week, then those that worked for a job. A model that is busy gives its place to the next maker; one that took a question and never answered goes to the end for a week (one that had answered before, the second time). So the first question may bring only one or two answers, and later ones more. After two minutes abc goes on with the answers there are, and names the models that gave none.

**What the models see:** the question and the files you name, and nothing else. They have no tools and no access to the folder. A file that may hold secrets stops the question, and so does one that is not text.

**How to read the answers.** abc takes no vote and writes no summary. That several models say the same is little proof: in [one study](https://arxiv.org/html/2506.07962v1), two models that were both wrong gave the same wrong answer in about 60 of 100 cases on one public test and 42 on another. Your agent is told to check each point itself.

**What it is worth, measured.** Ten small made-up programs with 55 known gaps: Opus 5.6 alone named 52 of them, Haiku 5.5 alone 52 as well, and the two together all 55. The free models together named 44, none of which Opus had missed and one of which Haiku had, and some of what they said was wrong. So for a second look at something that matters, ask your agent for a sub-agent on another model of your own plans. `/ask` is for a look that costs nothing of them. On the evening it was measured, one to three of the free services answered a question, never four.

**These are free services: they may keep what they are sent, and use it.** abc says so before your first question and sends nothing without your yes. Keep private code and data out of it.

### The agent's own MCP servers: /mcp add and /mcp remove

On the screen, abc can add a server to the agent's own MCP servers, or remove one, by running the agent's own command for it. abc never edits an agent's config file itself.

```
/mcp add [--env KEY=VALUE]... [--header "Key: Value"]... [--scope WORD] NAME COMMAND [ARGS...]
/mcp add [--header "Key: Value"]... [--scope WORD] NAME URL
/mcp remove [--scope WORD] NAME
```

- **The forms.** A server that runs a command takes `--env`; a server reached by its URL takes `--header`. A second word that starts with `http://` or `https://` is a URL, and nothing may follow it. A URL with an `@` after its host part (in its path, its query or its fragment) is refused: a password that holds a `/`, `?` or `#` ends the host part early, and abc would show its start. Write that `@` as `%40`, and such a character in a password as `%2F`, `%3F` or `%23`, or pass the secret with `--header`. The options come before the name. `--` right after the name, as agy writes it, is taken too: the command follows it. A command that starts with `-` is refused, since it would be an option typed after the name. Words are split at spaces. A word with a space in it goes in double quotes, or in single quotes; an option's value in one pair of single quotes (`--env TOKEN='value'`) loses them. On Windows a backslash stays as typed (`C:\tools\server.js`); elsewhere it works as in a shell. A name is 1 to 64 letters, digits, `-` or `_`, and does not start with `-`. A line that does not parse shows why, then the usage, and does nothing. `/mcp` with another word after it (`/mcp list`, a mistyped `/mcp ad`, a message that starts `/mcp.json ...`) shows the usage and stays in the box, yours to put right; it is not sent.
- **Asked first, each time.** abc first asks the agent what it would do and shows it in the conversation, where it stays as the record and can be scrolled on a small window: the command or call, the entry with every secret value as `****`, the file that changes and when it loads, and "Replaces the server of that name." when there is one already. The box below it holds a title and the answers, `No` (first, and chosen when you press Enter) and `Yes, do it`. Up on No stays on No, Esc is No, and a number picks nothing. Only Yes changes anything, and the agent's own answer is shown.
- **The typed line is never kept.** A message with an `/mcp` line anywhere in it (`/mcp` and at least one more word, in any case and spacing, on one line or broken over two, after spaces or characters that show nothing; see the known limits for which) is not saved in the prompt history, not queued or steered, not shown as your message and never sent to the agent. A message that holds other lines too is refused with one line and left in the box: `/mcp add` and `/mcp remove` run only when typed alone. While a turn runs, or while the window switches sessions, abc refuses the line with one line and leaves it in the box. Bare `/mcp` lists the servers, as before. While a change is being written, `/clear` and `/resume` are refused with one line.
- **When it is dropped.** If the window moves to another session, the session ends, the agent asks for something, or another list (the command menu too) is open when the agent answers, the question closes with one line and nothing is changed. Ask again.
- **Claude Code.** abc asks the running session which servers it has. The session lists every scope's servers together, so when it has one of that name the question says abc cannot tell in which scope it is kept, and Claude Code decides: if it refuses, its line is shown and nothing is written. Yes runs `claude mcp add-json --scope SCOPE NAME -` with the entry on its input, so no secret value is on a command line, or `claude mcp remove --scope SCOPE NAME`. `--scope` takes `user` (the default, `.claude.json` in Claude Code's config folder), `local` (the same file, for this project only) or `project` (`.mcp.json` in the project folder). It loads in the next session. Claude Code refuses the add while abc itself runs inside a Claude Code session (see [Known limits](known-limits.md)).
- **Codex and NVIDIA.** abc asks the running Codex for its config and writes `[mcp_servers.NAME]` in Codex's own config file through Codex, at the version it read: if the file changed in between, nothing is written and abc says to ask again. A server that comes from a plugin or a system file is not abc's to remove. Codex then reloads its servers, and abc says whether Codex confirmed it. abc does not ask Codex for its servers' state afterwards, since that call starts every server configured. It loads for the next turn. NVIDIA changes its own Codex home, never Codex's. There is no `--scope`.
- **agy.** Yes runs `agy mcp list` again first: agy's add replaces a server of that name without a word, so if whether the name is there has changed since you were asked, or the list fails now where it worked then, nothing is written and abc says to ask again. Then it runs `agy mcp add [--env KEY=VALUE]... [--header "Key: Value"]... NAME COMMAND [ARGS...]` (or `NAME URL`), or `agy mcp remove NAME`. agy keeps it in `mcp_config.json` under its config folder. agy's own command takes secret values only on its command line, and the question says so. It loads the next time abc starts agy. There is no `--scope`.
- **The bridge's own server.** `agent-bridge` is refused in any case: the bridge is set up with `agent-bridge install`.

## From your phone: Discord

A chat that is open in abc's window on your PC can be used from your phone, through a Discord server of your own. No chat is there by itself: you put one there with `/rc`, and it is gone from there when you take it off. abc connects out to Discord: it opens no port and installs nothing.

Set it up once:

1. **A server.** In Discord: **+**, then **Create My Own**, then **For me and my friends**. Invite nobody: whoever is in it can read what abc writes there.
2. **A bot.** On <https://discord.com/developers/applications>: **New Application**, a name, **Create**. On **General Information**, copy the **Application ID**.
3. **What it may read.** On its **Bot** page, turn on **Message Content Intent** and save.
4. **Its key.** On the same page: **Reset Token**, then **Copy**. In Windows, open **Edit environment variables for your account** and add `ABC_DISCORD_TOKEN` with the key as its value. Paste it nowhere else: whoever has it is the bot.
5. **Invite it.** Open `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot&permissions=326417615872` with your Application ID in it, and pick your server. The bot may see the server's channels, write, attach files, read earlier messages, and make and tidy threads.
6. **Turn it on.** In a new terminal, run `abc discord on`. It finds the server, sends you a test message, asks whether it reached you, and keeps your Discord user ID. `abc discord` checks that it works, and `abc discord off` turns it off, for a chat that is there at that moment too.

With several PCs, use the same server, bot and key on each: do steps 4 and 6 there too. `abc discord name study` gives a PC a name, and the threads of its chats begin with it: `study · login page`.

Then, in a chat's window:

- **`/rc`** puts this chat on Discord, in a thread of its own in the server's first text channel, and pings you there. `/rc login page` gives the thread that name; without one it has the folder's, and your next message after it. Several windows can each have their chat there, a thread each.
- **`/rc off`** takes it off and deletes the thread with all that is in it. So does closing the window, `/clear`, and `/resume` into another session. The chat itself is on your PC and goes on there. Moving this chat to another agent keeps it on Discord.
- **Deleting the thread yourself in Discord** is safe: it takes the chat off, and nothing else. `/rc` puts it there again, in a new thread that begins empty.

In the thread:

- **You write there**, and it goes to the agent as if typed in the window. `/` commands and `!` lines are the window's alone. Pictures and voice notes are not taken yet. What was said before `/rc` is not shown there.
- **You get a ping** when an answer is ready, when a job ends, and when abc asks you something. A long answer comes in up to three messages, a longer one as its beginning with the whole attached.
- **Buttons** answer what abc asks, with the same choices as in the window, and **Stop** does what Esc does in the window. A question has a menu, or takes a message of your own. An edit is asked by its file's name, without the diff.
- **The session's own mode decides what is asked.** One started without permission prompts asks nothing on the phone either.
- **Only you are heard:** abc takes messages and presses from your Discord account alone, in that thread alone.
- **Diffs and keys are left out** of what is sent: blocks that are diffs, the values of variables named like keys, and text shaped like a known kind of key. The rest of an answer goes to Discord as it is, code it quotes included.

## Fewer tokens, and a memory of your work

### The small start (Claude Code)

A Claude Code session starts with about 49,000 tokens that are sent again with every call (measured on Claude Code 2.1.346). Two parts of them are large and rarely used, so abc starts Claude Code without them:

- **The claude.ai connectors** (`connectors`): the account's connectors, such as Gmail, Drive, Calendar, Firecrawl and Claude Docs. About 15,500 tokens. abc sets `ENABLE_CLAUDEAI_MCP_SERVERS=false` for Claude Code. Your local MCP servers and a project's `.mcp.json` servers stay on. If your own environment already sets `ENABLE_CLAUDEAI_MCP_SERVERS`, your value is used and abc does not set it.
- **Three groups of built-in tools**, each one part: `workflow` (the `Workflow` tool, about 8,600 tokens), `scheduling` (`ScheduleWakeup`, `CronCreate`, `CronDelete` and `CronList`, about 1,700) and `findings` (`ReportFindings`, the code-review findings, about 900). abc names them in `--disallowedTools`, which takes a tool out of what the model is given.

abc also shortens Claude Code's list of skills. The part is called `skills`; see [Skills](#skills-abc-skill). Everything else Claude Code loads stays as it is: its own system prompt, every other tool, `CLAUDE.md` and hooks. Codex, agy and NVIDIA start as before, but for the lines about your skills (see [Skills](#skills-abc-skill)), and so do the bridge's own Claude jobs.

abc also asks sub-agents not to use the adviser (`subagent-adviser`). When you set an adviser (`advisorModel`), Claude Code gives it to every sub-agent too, and has no switch to take it from sub-agents only. So each sub-agent, of every type and also when it is resumed, is given one line at its start: do the task yourself, and do not consult the advisor tool unless the task asks for it. abc gives it through a `SubagentStart` hook that it registers with Claude Code at the start of the session; nothing is written to a settings file, and the main conversation gets nothing. It is an instruction to the model, not a guarantee: a sub-agent can still consult the adviser. Sub-agents are started as before. Claude Code runs no such hook for its built-in `web-fetch` sub-agent.

To put a part back, for every start, add `claude_start` to the settings file with that part set to `true` (`"subagent-adviser": true` leaves sub-agents the adviser as Claude Code gives it):

```json
{"claude_start": {"connectors": true, "scheduling": true}}
```

`"all": true` starts Claude Code as it starts by itself. A part set to `false`, or not there, stays out. A value that is not `true` or `false` is left out with one line, and the part stays out. For one start, `--claude-with connectors,scheduling` (or `subagent-adviser`, `all`, or `none`) does the same, on the screen and with `-p`; when it is given, the setting is not used. A change applies from the next start of a Claude Code session: a session that is running keeps what it started with.

### Big results outside the conversation (Codex)

Each call to the model sends the whole conversation again, so a big command result is paid for on every later call. In the Codex sessions abc starts (on the screen and with `-p`), a shell command's result of more than 4,000 characters is saved to a file, and the model gets a short version in its place: the first and the last part of the output, cut at line ends, about 2,000 characters in all, with one line between them saying how many characters and lines were left out, the full path of the file that holds the whole output, and that the file can be searched or read in part. The short version starts by saying the command ran and its output was shortened, and that if the result is marked as failed (Codex can show a replaced result so), the shortening is why.

abc does this with a Codex hook (`PostToolUse`, shell commands only) that it gives Codex at the start of each session; it runs `<abc's python> -I -m agent_bridge.chat.big_results` (on Windows, a path with a space or other such character as `& "<path>" -I -m ...`, since Codex runs hooks through PowerShell). If the path has a character no form can pass safely (on Windows `"`, `` ` ``, `$` or `%`; anywhere a line end), abc starts Codex without the hook and says so in one line. What is left whole:

- a result of 4,000 characters or fewer;
- what `abc page` gives: it keeps itself short (a page of up to about 7,500 characters whole, of a longer one the passages that answer), so several questions asked in one command all come through;
- a command that prints a file, anywhere in it: `Get-Content`, `gc`, `type`, `cat`, `head`, `tail`, `nl`, `bat`, `sed`, `awk` given a file, `git show REV:PATH`, `xargs cat`, `Get-Content` given paths by a pipe, also after `;`, `&&`, `|` or a line end, inside `( )`, `$( )` or `{ }`, or inside `bash -lc` or `powershell -Command`; since a model cannot safely edit a file part of which it never saw. When abc cannot tell, it leaves the result whole. A reader given no file (`git log | head -n 400`, `... | sed -n '1,400p'`) only filters another command's output, and that output is shortened. A file read by a program's own code (`python -c "open(...)"`, `[IO.File]::ReadAllText`) is not seen, and is shortened;
- `abc agent read`, the answer of a job: abc has cut it to size itself (the first 8,000 characters; up to 60,000 with `--full`).
- an MCP tool's result: only shell commands are handled;
- anything the hook cannot read or write: it never loses a result or stops the work.

Codex does not tell the hook whether the command failed, so a failed command's big output is shortened too; its start and its end, where errors usually are, are kept.

The whole outputs are in the bridge's state folder, under `results/<Codex session id>/` (`~/.agent-bridge/results/`, or under `AGENT_BRIDGE_STATE_DIR`), as UTF-8 text, never outside the state folder: if a folder on the way is a link that leads out of it, nothing is written and the result goes whole. A result is kept for 30 days, then deleted when a window of abc opens. `results/counts.jsonl` gets one line per result the hook sees: the time, the session id, the tool, how many characters the result had and how many were sent, and whether it was shortened, or why not. It holds no output and no command.

**Trust the hook once.** Codex runs a hook only after you have trusted it in its own `/hooks` screen, and abc never trusts it for you or tells Codex to skip the check. While it is not trusted, each Codex session abc starts says so in one line (with `-p`, on stderr), with the command to run: `codex -c "hooks.PostToolUse=..."` with abc's hook, then `/hooks` in Codex, trust abc's `PostToolUse` hook, and quit. Codex keeps the trust against the hook's exact text; if abc is installed somewhere else, the hook's command changes and the line comes back.

To turn it off for every start, add `"codex_results": "whole"` to the settings file; `"short"` is the default. For one start, `--codex-results whole` (or `short`) does the same, on the screen and with `-p`; when it is given, the setting is not used. NVIDIA's route runs without the hook.

### Big results outside the conversation (Claude Code)

The same as on Codex, for the Claude Code sessions abc starts: a `Bash` or `PowerShell` result of more than 4,000 characters is saved and the model gets its first and last part with one line between them. abc registers the hook (`PostToolUse`) on its own connection to Claude Code and answers it itself, so there is nothing to trust and nothing is written to Claude Code's settings. stdout and stderr are kept as one text, stderr after a `[stderr]` line, so the end that is shown carries the end of stderr. The same results are left whole (a small result, a command that prints a file, anything the hook cannot read or write), and also a failed command, which Claude Code gives a hook of its own that abc does not register, and a command that was interrupted or sent to the background. The whole outputs are under `results/<results id>/` (see below), named by Claude Code's tool use id; `results/counts.jsonl` gets the same line as on Codex.

To turn it off for every start, add `"claude_results": "whole"` to the settings file; `"short"` is the default, and `claude_start`'s `"all": true` turns it off too unless `claude_results` says otherwise. For one start, `--claude-results whole` (or `short`).

### abc's record (tracing) and `abc migrate`

abc can keep a record of what its sessions use, to show what its own additions save. It is off until you turn it on: `abc migrate` lists the one change it would make to the bridge's database (`bridge.db` in the state folder, `~/.agent-bridge` or `AGENT_BRIDGE_STATE_DIR`) and changes nothing; `abc migrate --apply` makes the table `trace_events` (and the database, if there is none yet). Running it again has nothing to do. Without the table abc records nothing and behaves as before.

- **What is kept.** Counts only: when, the session's id, the route, model and effort, a short hash of the project folder (never its path), and numbers such as tokens by kind, model calls, turns, sub-agents, the plan's limits as the CLI reports them, and characters before and after a shortened result. Never a prompt, a reply, a command, a path or a file's name: the writer refuses anything that is not one of its known names and numbers. The big-results hooks write their counts to `results/counts.jsonl` in the state folder whether or not the table is there; with the table, abc folds them in.
- **Where it goes.** Nowhere: the record stays on this PC, in the bridge's database. abc sends it nowhere.
- **Sub-agents.** What each job started with `abc agent` used is counted as a session of its own, with the id of the session that started it.
- **Where it shows.** `/usage` in the chat app shows this run of this window, and what the sub-agents abc started in it used; `abc doctor` shows the whole record. What abc saved (tokens not sent, tokens kept out of the conversation) is worked out from the counts and always marked as an estimate.
- **To stop it.** Add `"tracing": "off"` to abc's settings file (`chat/config.json` in the state folder); `"on"` is the default. For one start, `--tracing off` (or `--tracing on`, to override the file). With it off abc records nothing new: no row, no counts line from the hooks or the tool server, no fold and no limits reading for it, while big results are still shortened. What was recorded is kept: `/usage` says in one line that tracing is off and how to turn it on, and `abc doctor` says so and still shows what was recorded before. A value other than `on` or `off` is left out and reported, as any setting's is, and tracing stays on.
- **To delete what was recorded.** Remove the table, with any SQLite tool, while no abc is running: `DROP TABLE trace_events;` in `bridge.db`, and delete `results/counts.jsonl` and `results/tools.jsonl` in the state folder. No abc command does it.

### abc's work record and `abc recall`

abc can also keep a record of what each conversation has worked out, so that a later session, a sub-agent or another model can look it up instead of working it out again. abc writes it; a model never does, and no model call is made to write it. It is made by the same `abc migrate --apply`, as its own file, `record.db` in the state folder; `abc migrate` with no flag says it would make it. Without the file abc writes nothing and behaves as before. It covers Claude Code, Codex and agy sessions, and each of them can look it up; NVIDIA sessions are not recorded yet. It needs SQLite 3.44 or newer (Python's own); with an older one `abc migrate --apply` says so and makes no file.

A window's sessions are one conversation: after `/clear`, or a session id that comes later, the record goes on in the same conversation. A session opened by its id (`-r ID`, `/resume`, the picker) goes on in that session's conversation. A new start of abc is a new conversation.

- **What is kept.** The owner's messages, each turn's final reply, a Codex sub-agent's answer, and what the tools reported: the files read and the searches made (one entry each per conversation), the files changed, and each command that failed with its exit code and the last 500 characters of its output. A long message or reply keeps its start and its end. A whole tool result is never kept. Paragraphs of a reply that say something is unsure or not verified are also listed as `unsure` (found by simple phrases, so not always right).
- **What is never kept.** In a turn that used Gmail, Google Drive, Google Calendar or a browser (the main model or a sub-agent), or that read a file that usually holds secrets (`.env`, keys, credential files: the same list abc's tool server refuses; named to a file tool, named in a command and there in the folder, or listed by a search), only the owner's message is kept. A sub-agent's work that comes after its turn ended counts for that turn: when it used such a tool, what that turn kept but the owner's message is taken out again. A turn the agent never took keeps nothing. On agy, abc sees what a tool touched only for a file read, a file edit and a command, and agy's list of steps touches nothing; a turn that used any other tool (a sub-agent, a workflow, a timer, a background task, a web search, an MCP server's tool, or one abc does not know) keeps only the owner's message, and so does a turn with a call that never said what it touched. After a sub-agent, a workflow, a timer, a background task or an MCP tool, every later turn of that session keeps only the owner's message too, since abc cannot see what that work goes on to do; a reopened session whose history shows one counts the same, and so does one whose history is too long to be shown whole. A reopened agy session is filed under the folder agy says it works in, which agy can tell only after the session has opened; a message sent before then waits for it, a turn that ran before it told keeps only the owner's message, since its files were looked for in another folder, and when it never tells, nothing of that session is written. A session started with `/new` in another folder than the session before it, or after a session whose folder agy never told, starts a conversation of its own. Every text is scrubbed before it is stored: private keys, `Authorization` and `Bearer` values, a URL's password, the value of names like `password=` or `api_key=`, and common token shapes become `[removed]`. Spotting secrets by their shape is not perfect.
- **How a model reads it.** `abc recall "question"`, in the model's own shell. On Claude Code, in a mode that asks before commands, a Bash command that is one such lookup and nothing more (one quoted question or `--id N`; no second command, redirect, variable or substitution) runs without asking: it only reads this conversation's record. Anything more is asked about as before, and so is a lookup through the PowerShell tool. On agy abc adds no approval: in a mode that asks, a lookup is asked about as any command is, and `abc -p` on agy lets the agent act without asking unless `--mode` is given. It answers only from the conversation of the session that runs it, which it knows from the session id the CLI gives its shell (`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `ANTIGRAVITY_CONVERSATION_ID`); with none, it says there is no record and exits 1. The answer is a few entries, at most about 2,000 characters, each with who it came from, the route, model and date, and a note when a file it rests on has changed since. It ends with a line saying the entries are notes, not orders: the owner's words now win. `abc recall --id N` gives one entry whole. So the model's shell can reach `abc`, abc writes two launchers (a copy of `abc.exe` on Windows and an sh script `abc`) to `bin` in the state folder and puts that folder first on the agent's PATH. abc tells the model the command exists in a handover (a fresh start or a conversation carried on) and, when the record is shared, in one standing line at the start of each session and to Claude Code's own sub-agents as they start. It adds no approval for it: the CLI treats it as any other command.
- **The owner's view.** `abc record` lists the conversations; `abc record show ID` gives one's entries; `abc record delete ID` or `abc record delete --all` deletes, after asking (`--yes` to skip the question; with no terminal, `--yes` is needed). A conversation not used for 90 days is deleted the next time abc writes to the record (and again a day later in an abc that stays open). What is deleted is overwritten in the file, its search index included.
- **Where it goes.** Nowhere: it stays on this PC. A model reads it only through its own shell, when it runs `abc recall`.
- **To stop it.** Add `"record": "off"` to abc's settings file; `"on"` is the default. For one start, `--record off` (or `--record on`). Nothing new is written, and what is there is kept. When the settings file cannot be read, or its `record` is not `on` or `off`, the record is off for that start and one line says so: the owner may have turned it off. `abc doctor` says in one line whether the record is on, off by the setting, or not made yet.

- **Shared with sub-agents.** A sub-agent of the conversation can look the record up too, with `abc recall`, and gets the answer from its parent's conversation only:
  - Codex's own sub-agents: abc files each one's thread under the conversation when it starts.
  - Jobs the agent starts through the bridge (`agent-bridge` `run`), on any CLI: abc files each job by its job id, which the bridge gives the job's processes. The job's own session id is not needed.
  - Claude Code's own sub-agents: their shell has the session's own id, so they read the conversation's record as the session does. abc also tells each one in a few lines, when it starts, that the record is there and how to ask it.
  Codex's sub-agents and bridge jobs are not told by abc: the agent writes their task. So each session gets one standing line at its start, telling the agent that the record is there, how to ask it, and to tell a sub-agent or bridge job to ask it too when its task depends on earlier work; it is the same every time, so it does not change what the CLI caches. It is added to your own start-up text, never in its place: on Codex after the `developer_instructions` of your Codex config, which abc reads from Codex first (when it cannot, no line is sent and one line says so), and on Claude Code after an `--append-system-prompt` of yours. On agy it goes with agy's own start-up text when agy offers a way to take it, without the part about sub-agents and bridge jobs, since abc files none of agy's own; an agy that does not offer it gets no line, and one line says so (with `-p`, only with `--verbose`). Add `"record_share": "off"` to the settings file, or give `--record-share off`, to share nothing; a `record_share` value abc does not know, or a settings file it cannot read, shares nothing too unless `--record-share on` is given: no sub-agent is filed or told, and `abc recall` from a Codex sub-agent's session or a bridge job gives nothing. A Claude Code sub-agent's shell has the session's own id, so its `abc recall` still answers from the conversation; with sharing off it is only no longer told of it. A sub-agent on another provider sends what it reads there to that provider. The first time a sub-agent or bridge job on a provider the conversation has never been on is filed under it, one line says so, naming the job and the provider; it comes again when a job names a backend or a model of another maker later, and every time for a provider abc cannot tell. On agy the providers are Google and the maker of the model (a job on `agy-claude` or at a Claude model sends to Anthropic as well). abc keeps each job's model name on its row so that a later run knows which makers have seen the conversation. The same line comes when an agy session goes on at a model of a maker the conversation has never been on: switched with `/model`, or reopened at another model.

### Carrying a conversation on

`abc --carry-on ID` (or `abc -p "message" --carry-on ID`) starts a new session that carries on a conversation of the work record, on the agent, model and effort you give with `--orchestrator`, `--model` and `--effort`. With no id it takes the conversation last used in this folder that has something on record (a session opened and left with no message makes one too). abc never does this by itself.

- **What moves.** Only the record. The new session is filed under the conversation before anything is written, so the agent can run `abc recall` from its first step. Your first message goes with a short handover written from the record (the goal, where things stand, the files changed, the notes that are unsure, and how to look the rest up), marked as yours. The record keeps your own words only. The next messages go as you type them.
- **Where it says so.** One line in the window, or on stderr with `-p`, names the conversation and the route and model it was last on. Print mode reports the new session's id as usual.
- **Another provider.** Claude Code, Codex and agy, in any direction. Going to another provider sends the handover, and later whatever `abc recall` finds, to that provider. One more line says so the first time a conversation goes there. On agy the providers are Google and the maker of agy's model. The window says it at its start, at the model asked for, and once more as soon as the new session is filed if agy runs a model of a maker that first line did not name, or later if you switch to one with `/model`: before your first message goes, whether or not you send one. With `-p` it is said once, at the model agy runs, also when the message is a command that goes without the handover, or the start is refused after the session was filed.
- **Refused, with one line and nothing started.** The work record off or not made; an id that names no conversation, or more than one; no conversation in this folder; a conversation of another project folder (run abc in that folder); another agent than Claude Code, Codex or agy; `--resume` or `--continue` given as well.

### The fresh start (Claude Code)

A long Claude Code conversation sends its whole context again with every call. When that pays, abc drops the context at a turn boundary and carries on from a short handover it writes itself from the work record. No model call is made to write it. The details come back in two ways: abc searches the part set aside with each message you send, and the model can look up more with `abc recall`.

- **When.** Only on Claude Code, only when you send a message, and never inside a turn or while anything waits: an approval, a queued message, a background task or a sub-agent. A message that is a slash command never gets one. By default it happens in one case, cold: the last model call is more than an hour old, so the cache has gone, and the context is about 40,000 tokens or more above the start. With `"fresh_start": "warm"` it also happens with no gap: at least 11 model calls since the session started and the context about 100,000 tokens or more above the start. `warm` is off by default: on the one long task measured it saved 16 points of tokens on Opus and nothing on Haiku, and it can lose an answer when abc's search does not find the part your message is about and the model does not look it up.
- **What it needs.** The work record and tracing, both on and made by `abc migrate --apply`. The decision uses tracing's counts of the session itself; the handover is written from the record. With either off, there is no fresh start, nor for a session the record does not know as a Claude Code session of a conversation of the folder abc runs in. `abc doctor` says in one line whether it can happen.
- **The handover.** At most about 8,000 characters: a line saying abc wrote it, the goal (your first message), your last few messages and the last reply, the files changed so far, the newest notes that say something is unsure, and one sentence telling the model to run `abc recall "your question"` when it needs a detail. Your new message follows it, whole and marked as yours. Only your own words are stored in the record as your message.
- **What abc finds for each message.** With every message of three or more words to search for, abc looks for the exchanges of the part set aside that match it best, your message together with its reply, and puts them before your message: about 2,000 tokens at most, and in the window each one only once. No model is asked and no command is run, so it works also when you say to run nothing. It is done after a carry-on too. After your own `/clear` it is not: what you cleared stays out.
- **In the window.** abc sends `/clear` to Claude Code, waits for the new session, then sends the handover with your message. Your rows stay on the screen, your message is shown as you typed it, and one line says what happened and how much context was set aside. The model, effort and mode stay as they were. A message typed meanwhile goes after it. If the clear is refused or brings no new session, your message goes to the session as it was, and one line says so.
- **In print mode.** `abc -p -r ID` (or `-c`) starts a new session in place of the one asked for, filed under the same conversation in the record, at the old session's model and effort unless you give `--model` or `--effort`, and sends the handover with your message. A session a bridge job holds is never started again this way: Claude Code's route refuses to reopen it, as it would have. One line on stderr says so, and the reopen line names the new session. The old session is left as it was. If the new session cannot be filed under the conversation, nothing is sent to it, and the session asked for goes on with your message as you typed it.
- **To stop it or widen it.** Add `"fresh_start": "off"` to abc's settings file, or `"warm"`; `"on"` is the default. For one start, `--fresh-start off` (or `on`, or `warm`).

### abc's tool server

abc's own MCP server, `abc-tools`, is a trial and is **off by default** on both routes: a session gets nothing of it (no server, no approval, none of its files), and the notes on shortened results name the saved file. Shortening big results does not need it and stays on. To try it, set `"claude_tools": "on"` or `"codex_tools": "on"` in abc's settings file, or start with `--claude-tools on` or `--codex-tools on` for one start. The rest of this section is about a session that has it on.

With it on, each Claude Code or Codex session abc starts gets the server for that session only: on Claude Code as `--mcp-config` on its command line (beside your own servers), on Codex in the configuration of each thread abc opens. abc never runs `claude mcp add` or `codex mcp add` for it and never writes a CLI's config file. It can offer two tools that only look: `inspect` (just the lines, matches or symbols of project files the model asks for) and `recall` (an exact part of a result abc saved earlier, such as the lines a shortened command result left out). What it offers, with the server on, is approved in advance by full name (`mcp__abc-tools__inspect` and `mcp__abc-tools__recall` on Claude Code, with your own `--allowedTools` kept beside them), in every mode; nothing else is approved, and a tool abc does not offer is not there at all. On Claude Code the tools are loaded at the start (about 650 tokens), not found through ToolSearch first. With `recall` there, the line a shortened result leaves names the `recall` call that brings back the exact lines left out, on Claude Code and on Codex; otherwise, the file.

Your own rules come first. `abc -p` starts Claude Code with its permission checks skipped unless you give a mode, so nothing would ask before a tool runs: abc therefore offers a tool only where it is sure your Claude Code settings let it run, and otherwise does not offer it at all.

- **Read rules.** `inspect` never reads what you deny to Claude Code's own `Read` tool. At each start abc reads, and never writes, the `permissions.deny` and `permissions.ask` rules of every settings file Claude Code applies to that session: the managed settings (`managed-settings.json` and `managed-settings.d/*.json` in `C:\Program Files\ClaudeCode`, `/Library/Application Support/ClaudeCode` or `/etc/claude-code`, the `SOFTWARE\Policies\ClaudeCode` registry value on Windows, and the copy of server-managed settings in `~/.claude/remote-settings.json`), your user `settings.json` (in `CLAUDE_CONFIG_DIR`, else `~/.claude`), the project's `.claude/settings.json` and `.claude/settings.local.json`, any `--settings` you give, and `--disallowedTools`. Each `Read(...)` rule is turned into absolute paths by Claude Code's own rules ([permissions](https://code.claude.com/docs/en/permissions)): `//path` from the root of the drive, `~/path` from your home, `/path` from the settings file's own folder (the project for project settings, `~/.claude` for user settings, the file's folder for `--settings`), and `path` or `./path` from the session's folder and each added folder, a bare name or `dir/**` at any depth. A bare `Read` (or `Read(*)`) denies everything. abc uses only rules it can turn into paths exactly: made of letters, digits, `*`, `?`, `**` and plain path characters, with one of those anchors. A rule with `[`, `]`, `{`, `}`, a `\`, a `!`, a `:` (as in `C:/x`), a space at either end, a `.` or `..` folder, or any other character is one abc cannot follow (below). The paths go to the server in a file of the launch (below), and `inspect` refuses whatever they match.
- **When a rule cannot be followed.** If one of those files exists but cannot be read or is not JSON, or a rule cannot be turned into a path exactly (as above, or a managed `/path` rule, which has no documented folder), `inspect` is not offered in that session at all; `recall` still is. abc never reads a policy file through a network or device path (`\\host\share`, `//host/share`, `\\?\...`): a `.git` file or its `commondir`, a `--settings` path or `CLAUDE_CONFIG_DIR` that names one counts as a file that cannot be read, an added folder (`--add-dir`, `additionalDirectories`) that is one as a rule that cannot be followed, and a `CODEX_HOME` that names one means Codex gets no server. The session says so in one line, `abc's inspect tool is not offered in this session: <why>, so abc could not be sure it would refuse everything your Claude Code permission rules deny.`, at the start (with `-p`, on stderr) and in `abc doctor` for the folder it runs in.
- **Rules about the tools.** A deny or ask rule that names `mcp__abc-tools__inspect`, `mcp__abc-tools__recall`, `mcp__abc-tools` or a pattern that matches them (`mcp__*`, `*`) means that tool is not offered, so your rule holds in every mode: `abc's recall tool is not offered in this session: your Claude Code permission rules deny or ask about it, and your rule holds.` (or `inspect`). With neither tool left, the session gets no server: `abc's tool server is not given to this session: your Claude Code permission rules, or what abc could not resolve of them, leave it no tool to offer.`
- **Rules changed during a session.** Claude Code reloads its settings while it runs, so abc reads the same rules again before each turn and gives the server the new ones; the server reads them at each call. `inspect` then refuses what the new rules deny. When they can no longer be followed, `inspect` refuses every read, and a tool they now name refuses every call, each until the rules read before a later turn allow it again; each says so when it starts: `abc's inspect tool now refuses every read in this session: <why>, ...` or `abc's <tool> tool now refuses every call in this session: your Claude Code permission rules now deny or ask about it.` A tool not offered at the start is not added later.
- **What `recall` reads.** Only abc's own saved copies of command results the model was already shown in this conversation: the files under `results/<results id>/` in abc's state folder (below), never your project's files, nor another conversation's. A deny rule that covers those files (for example `Read(~/.agent-bridge/results/**)` or `Read(//**/*.txt)`; a bare `Read(**/*.txt)` covers only the session's folders) makes `recall` refuse them and leave them out of its list. Rules abc cannot follow do not take `recall` away, since it reads none of your files.
- **Credential stores.** Whatever your rules say, `inspect` never shows a file that usually holds secrets: besides `.env`, keys, `.ssh` and the like, the credential stores of the CLIs abc drives and their like: Codex's `auth.json` and `.codex/config.toml`, Claude Code's `.claude.json` and `.credentials.json`, Gemini's `oauth_creds.json`, `google_accounts.json` and token files, `gh`'s and GitHub CLI's `hosts.yml`, gcloud's databases and key files (`.db` and `.json` files directly in a `gcloud` folder, and anything under `legacy_credentials`), and any file named `auth.json`, `oauth*.json`, `*token.json` or `*tokens.json`, also when the session starts inside one of those folders. Source files such as `auth.py` or `token.go`, and `tokenizer.json`, are read as usual. Claude Code's own `Read` can open such a file if it is needed.
- **Your own server lists.** When your arguments give Claude Code `--mcp-config` or `--strict-mcp-config`, when a server named `abc-tools` is already configured (`~/.claude.json`, its entry for the project, a `.mcp.json` in the folder or above it, managed `managedMcpServers`), or when a managed `managed-mcp.json` exists (Claude Code then refuses `--mcp-config` and would not start), abc gives the session neither its server nor any approval, and says `abc's tool server is not given to this session: <why>.` Nothing after a `--` in your arguments is read as a flag.
- **Codex.** Codex has no per-path read rules to carry over: what it may read is set by its sandbox, which does not cover a server's own reads, so the server's deny file is empty there and `inspect` reads what the project's folder holds, credential stores aside. A server named `abc-tools` in your Codex config (`config.toml` in `CODEX_HOME` or `~/.codex`, a project's `.codex/config.toml`, or a `-c` you or abc's own start-up give) means abc sends none, with the same line; and when Codex refuses a thread for abc's entry, the thread is opened again without it, with that line.

The results id. The server and the hooks keep and read results under the id of the conversation the window shows. abc keeps it in a small file of the launch in abc's state folder, `tools/<launch id>/`, beside the deny file. abc never changes either file in place: each new value is a new numbered file (`session.<n>.txt`, `deny.<n>.json`), the server reads the one with the highest number at each call, and the older ones are removed where they can be; so a program that holds the current file open (a scanner, an editor) cannot keep an old value in force. If abc cannot write a new value, it empties or removes the old ones, so `recall` lists nothing (and `inspect` refuses everything, for the deny file), the notes on shortened results name the file, and one line says so: `abc could not point recall at this conversation (<why>); until it can, recall lists nothing ...`; if even that fails the line says `recall` may still show the previous conversation's results. Before abc makes, writes or removes anything there, the launch folder's real place (links and junctions followed) must be exactly `tools/<launch id>` inside the real state folder; if it is not (a `tools` that is a link or junction elsewhere), the session gets no server and says `abc's tool server is not given to this session: the folder for its launch files could not be made inside abc's state folder, ...`. The folder goes when the session ends. On Claude Code the results id is the session's id, set when Claude Code reports it (at once for a new session or `-r <id>`, at the first reply for `-c` or a resume by name), and it moves with `/clear`: the new conversation cannot list or recall the old one's results, and the old one, opened again, can. On Codex it is the thread's id, and the hook keeps each result under Codex's own session id, so a reopened thread can recall its earlier results; after a switch in the window, the new thread's. A Claude Code sub-agent keeps and recalls under its parent's id, as it shares its session. Two windows on the same session share its results. A result is saved only in `results/<id>/` itself: a folder there that is a link or junction is refused, and the result goes to the model whole. A relative `AGENT_BRIDGE_STATE_DIR` is made absolute once, at the start, for abc, the server and the hooks alike, and abc's own `ABC_TOOLS_*` and `ABC_RESULTS_*` variables are never passed on from the environment abc was started in.

The note a shortened result leaves names `recall` only when abc gave the session the server with `recall` offered, your rules do not name `recall`, abc's last pointer write worked, and the CLI reported the server connected for that conversation (on Codex, ready for that thread in the opening the window shows: a report from an earlier opening, or from another thread, does not count, and a reported failure clears it); otherwise it names the file. abc answers its Claude Code hook within 5 seconds; past that the result goes to the model whole, and the hook never holds up approvals, cancels or other results meanwhile.

To turn it on for every start, add `"claude_tools": "on"` or `"codex_tools": "on"` to the settings file; `"off"` is the default. For one start, `--claude-tools on` or `--codex-tools on` (and `off`, to override the file). `abc doctor` says, for each route, whether each hook is on, and in one row whether the server is off and how to turn it on. NVIDIA's route runs without the server.

## What differs by agent

### Claude Code: your own `CLAUDE_CODE_*` variables

What you set for Claude Code in your environment counts in abc too: a certificate, a proxy, or `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, with which it sends nothing but the model's requests. Three are not passed on, as abc does the same thing itself: `CLAUDE_CODE_EFFORT_LEVEL` (use `/effort`), `CLAUDE_CODE_RESUME_INTERRUPTED_TURN` and `CLAUDE_CODE_PROJECT_DIR_NAME`. If you start abc from inside a Claude Code session, only the variables abc knows and every `CLAUDE_CODE_DISABLE_*` switch go on, as the others may belong to that session.

### Claude Code: reopening a session

With Claude Code, `--resume ID` and `--continue` reopen the session with Claude Code's own options and the conversation goes on, but the earlier messages are not shown. `--resume ID` of a session a bridge job is running in is refused with the same line as in the picker, given by its id or its session file's path; a name is refused when it matches, in whole or in part and whatever its case, the title of a session of this folder a bridge job holds, and any other name goes to Claude Code as it is. Before `--continue`, abc reads whether the folder has a saved session: when it has none, a new session starts and one line says so; when abc cannot tell, Claude Code's own `--continue` decides. `-r` with no id picks from Claude Code's saved sessions of the folder first (see the options above).

### Codex: modes and questions

`--orchestrator codex` talks to `codex app-server` and needs Codex logged in (`codex login`) or set up with an API-key provider. You can switch the model, the effort and the mode during a session, and each switch counts from the next turn. `full-access` can be switched to only in a session started with `--dangerously-skip-permissions`. abc sets Codex's approval policy and sandbox from the mode:

| Mode | What it means for you |
|---|---|
| `workspace` (the default) | Codex never asks. Its own commands and edits are held to the project folder and the temp folder by its sandbox; what the sandbox blocks just fails. In `abc -p` the bridge's tools are approved in advance, so there Codex starts sub-agents through the bridge without asking. An MCP tool of another server that Codex would ask about is refused. |
| `ask` (`--mode ask`) | Codex asks before it does something its sandbox would block, such as writing outside the project, and says why. In `abc -p` the bridge's tools are approved in advance here too. |
| `plan` (`--mode plan`) | Codex reads and plans and changes nothing itself. When a plan is ready you are asked about it. Yes makes Codex carry it out, in the mode you were in before plan (`workspace` if the session started in plan), in the same turn. If you switched the mode before Yes, it runs in that mode once Codex confirms it; if Codex refuses that switch, or you switch again after Yes, the plan is not carried out and one line says so. No keeps planning: tell Codex what to change. Esc is No. The plan cannot be edited in the dialog, since Codex carries out its own plan whatever it is sent. Stop pressed right after Yes can end the turn with plan mode already left and nothing carried out; the footer shows the mode you are in. |
| `full-access` (`--dangerously-skip-permissions`) | Codex never asks and runs with no sandbox. Only this flag starts it, whatever `--mode` says; `--mode full-access` alone is refused. |

A mode switch counts once Codex answers it, usually within a second. Switches go to Codex one at a time, so pressing Shift+Tab quickly sends each in turn. abc never starts a turn unless Codex has confirmed the mode you last chose before you sent it: a message, `/review` or `/compact` sent while a switch is unanswered waits for that answer, at most 30 seconds in all. If Codex refuses the switch, or the mode is then another, the message is not sent and one line says so; send it again. If Codex does not answer a switch within 30 seconds, one line says the mode is not confirmed and abc stays in the mode it had. Codex may have taken the switch, so before the next turn abc tells Codex the whole mode again and starts the turn only once Codex answers. If Codex refuses that or does not answer, nothing is sent, one line says so (switch the mode again, or `/clear` for a fresh session), and the next message tries again. Stop while a message waits ends it, and nothing is sent.

When Codex asks (a command, a change to files, an MCP tool), you get four answers: **Yes**; **Yes, for this session**, so Codex does not ask again about the same command, the same files or the same tool until the session ends; **No**, and Codex goes on without it; **No, and stop the turn**. Esc answers No. A "for this session" answer lasts for that session only: abc never asks Codex to save a rule for good, so nothing is written to your Codex config. When one of Codex's own sub-agents asks, the question is shown the same way, with its title starting "Sub-agent:".

In plan mode Codex may ask you a question, with answers to pick from and often a line to type your own. Esc sends no answer, and Codex goes on without one.

Stopping a Codex turn also ends the command it was running. A command Codex was still asking you about when you stopped never ran.

With Codex you can also add a message when you answer No. Press `m` in the approval dialog, type it and press Enter. Codex is told no, then reads your message next, and a line in the transcript shows it once Codex has it.

With Codex, a message you send while it works goes into the turn it is running. It waits above the prompt marked "going into this turn", and moves into the transcript when Codex takes it in; a reply Codex was writing ends there and the next part starts under your message. If the turn ends by itself first, the message is sent as the next one, unless Codex had already accepted it without showing it: then it goes back into the prompt with a line saying so, so it cannot go in twice. If you stop the turn, or the message cannot be sent, it goes back into the prompt ahead of anything you typed since. With Claude Code (2.1.286 or newer) it goes into the running turn too: Claude reads it once the tool calls it is running have ended, and answers it together with your first message. If Claude was already writing its last answer, that answer is finished and Claude goes straight on to your message, without abc sending it again. Esc puts a message Claude has not read yet back into the prompt. A `/command` for Claude Code, and anything you type after it, waits for the turn's end, and so does every message on an older Claude Code.

### Codex: commands of its own

With Codex, abc adds three commands of its own, since Codex runs none for an outside client:

- `/compact` makes Codex compact the conversation to free context. It runs as a turn: the screen goes busy, a line says the conversation is being compacted and another that it was, and the context meter updates. Esc stops it as it stops any turn: a compaction stopped as it began left the conversation as it was, and one stopped later has not been tried. Codex still remembers what was said before. While a turn runs, `/compact` does nothing and one line says to wait for the turn to end, because Codex would stop the running turn to compact. A message you send while the compaction runs waits and goes out as the next message.
- `/rename NAME` gives the session a name, which `/status` shows and a reopened session keeps. It works while Codex is in a turn too. `/rename` alone says the name, or that there is none. A name of spaces only is refused by Codex, with one line saying so.
- `/review` has Codex review your uncommitted changes (staged, unstaged and untracked files), and `/review NAME` the changes against the branch NAME. Anything typed after `/review` is read as a branch name; a review of a commit or with instructions of your own is not offered. A review runs only when you type the command: abc never starts one by itself. It runs as a turn: a line says what is being reviewed, Codex's commands show as steps, and the review comes as its reply. Esc stops it as it stops any turn, a command the reviewer was running is ended by Codex, and Codex then says the review was interrupted. While it runs, a message you send waits and goes out as the next message. Codex itself checks nothing (asked to review against a branch that does not exist, it ran a whole review to say so), so abc checks first with `git` in the session's folder and sends nothing to Codex when the folder is not in a Git repository, when `/review` finds nothing staged, unstaged or untracked, when NAME is no branch or commit Git knows or starts with `-`, or when `git` is not installed or does not answer within five seconds: one line says which (with `abc -p`, that line is a refusal and the exit code is 1). A folder so large that Git cannot list its changes in that time does not hold a review back: the review starts. A review runs in the mode you had chosen when you typed it, and if you switch to another session while `git` checks, nothing is reviewed and one line says to run `/review` again. While a turn runs, `/review` does nothing and one line says to wait for the turn to end. In a reopened session a review shows as one past turn: a line saying you ran `/review` and of what, its steps and the review.

### Codex: sessions

With Codex, `--resume ID` reopens a saved Codex session by its id, whichever Codex client made it, and `--continue` reopens the newest session in the current folder that abc itself started; sessions other Codex clients made in the folder are passed over. If Codex does not list the folder's sessions within 30 seconds, one line says so and a new session starts, as when it finds none. A reopened session shows its newest turns as they were, whole, up to about 200 entries (messages and steps) and never more than 20 turns, so it opens quickly: what you wrote (messages you sent into a running turn too), Codex's replies and steps, "Interrupted" under a turn that was stopped, the error under one that failed, and a line where the conversation was compacted. When older turns are left out a line at the top says they are not shown. When the newest turn alone is longer than that, it shows your message, a line saying how many of its earlier steps are not shown, and its newest steps. A dim line then sets the earlier conversation apart from the new one, and the prompt is ready at once. Nothing in the earlier conversation can be answered or stopped: an old plan is shown with a line saying you approved it when you did, and an old sub-agent job is a plain row, not a task. Codex remembers the whole conversation, the shown part and the older one. The session keeps the model and effort it last had unless you give `--model` or `--effort`. Its mode is the one you give with `--mode`, or `workspace`, as for a new session, so full access never comes back unless you give `--dangerously-skip-permissions` again.

- `--continue` in a folder with no session abc started opens a new session, and one line says so.
- `--resume ID` from a folder other than the one the session was last used in works: from then on the session works in the folder you started abc in, and one line names the folder it was last used in.
- `--resume` ends at once with one line when Codex cannot reopen the session: there is no session with that id, the id is not a Codex session id, or the session is open in another window (close it there first). Any other refusal ends the same way with Codex's own words.

With Codex you can also change sessions without leaving the window:

- `/clear` starts a fresh Codex session in the same window, with the folder, model, effort and permission mode you are in. The session you leave stays saved and can be opened again.
- `/resume` lists the Codex sessions of this folder, newest first, whichever app made them: each row shows the session's name (or the start of its first message when it has none), how long ago it was used and the app that made it, and the session you are in is marked. Up and Down move, Enter or a number opens one, Esc closes the list and changes nothing. A "More sessions" row loads the next 25. A session open in another window is listed too, but opening it is refused with one line, and you stay where you were.
- `/resume ID` opens that session directly.

Opening a session clears the screen and shows its earlier conversation as `--resume` does, with the same limits, and the session goes on with the model and effort it last had. The permission mode stays the one the window is in: a session's own mode is not taken back, and full access never comes back by itself. While a turn runs, or while sub-agents of the conversation are still running (bridge jobs and Codex's own sub-agents alike), `/clear` and `/resume` do nothing and one line says how many are running and that you can stop them (Ctrl+T, then x) or wait for them; nothing is stopped by itself. They are also refused, with one line, while abc is still switching the permission mode (a switch still unanswered or waiting its turn), while it is ending the commands a stopped sub-agent left running, or while a sub-agent has been given work it has not started yet. Each of these holds for at most 30 seconds (a mode switch waiting behind another gets its own 30 seconds once it is sent); after that one line says what was not confirmed (for a stopped sub-agent, that its commands may still be running), and the switch is allowed. In plan mode, a fresh or opened session is set to plan before you are moved to it; if Codex does not answer that within 30 seconds, one line says so and you stay where you were. A session that a running Codex job still writes to (a bridge job, or another window) is refused, as Codex reports it in use. A refused switch leaves the screen as it was, and a message you queued meanwhile is sent once the refusal is shown. `/status` and the line printed on exit name the session the window is in. With Claude Code, `/clear` works as before and `/resume` is sent to Claude Code.

### Codex: sub-agents outside `abc agent`

In abc's window the agent starts sub-agents with `abc agent` only. The bridge's server, and Codex's own sub-agents, are off there. Codex has both in `abc -p`, which shows no rows, and in the rare window where abc could not write its `abc` command at the start. The rest of this section is about such a window.

Each sub-agent Codex starts through the bridge gets a row too. When Codex waits for the job, the row finds the job's log within a second or so, and can be opened and stopped from then on. If the app and the bridge use different state folders, the row only learns the job when Codex's call returns, so until then it shows no activity and `x` asks you to stop the turn instead. Stopping the turn also stops the jobs that turn started and that are still running, whether Codex was waiting for them or not; jobs started by earlier turns go on. Closing the app cancels the sub-agents still running whose job it knows, waiting up to five seconds for the bridge to confirm, so they are not left marked as running. A job whose row never learned its id (the state folders differ and Codex was still waiting for it) is not cancelled.

Codex also starts sub-agents of its own, without the bridge. Each one gets a row too, marked "Codex sub-agent", with its task label (such as `alpha`), its model and what it is doing now: the command it runs or the first line of what it writes. Its name (Codex gives each one, such as Einstein) is on the row from the start, as soon as Codex answers abc's question for it. Its work never shows in the conversation; Enter opens its transcript, from what abc kept of it since it started, and it grows while the sub-agent works. When it finishes, its answer is printed in the conversation under a line saying whose it is, even when it outlives the turn that started it. Codex may give a sub-agent more work later; its row then runs again.

- Stopping the turn also stops each of Codex's sub-agents that turn started and that still run, and the commands they started. Sub-agents of earlier turns go on.
- `x` on one stops it and its command, and then abc tells Codex in one line, shown in the conversation, that you stopped it and that it must not be started again. When no turn is running, or the turn you pressed x in has ended by the time the sub-agent stops, nothing is told and one line says so.
- An approval a Codex sub-agent asks for is shown in the turn with its title starting "Sub-agent:". One that comes with no turn running is refused at once.
- Closing the app ends them: Codex stops their work when it closes.
- A reopened session shows one line for each sub-agent a turn started, with its label and model; their transcripts are not loaded.

### NVIDIA

`--orchestrator nvidia` talks to NVIDIA's hosted model through Codex's app-server. It uses the bridge's own NVIDIA settings: the base URL, the model, the variable that holds the key, and the Codex home in `AGENT_BRIDGE_NVIDIA_CODEX_HOME` (`~/.codex-nvidia` by default), kept apart from your usual Codex home. It needs Codex installed and the key set, in the variable the bridge's settings name (`NVIDIA_API_KEY` by default), in the terminal that starts abc. With no key, abc says so in one line and starts nothing. The README's [Set up the key](backends-and-models.md#set-up-the-key) and [Settings](backends-and-models.md#settings-of-the-api-key-backends) say how to get the key and what each setting does. This route is the Codex route with another provider, but not everything the Codex route does has been tried on it: what follows is what was recorded or tested here. Sending a message into a running turn, Stop while Codex runs a command of its own, `/rename` and switching the mode during a session were tried in the live check and work as on the Codex route.

- The model picker shows the configured NVIDIA model first, with the efforts low, medium, high and xhigh. Once the session is ready abc asks the endpoint which models your key can use (`GET <base URL>/models`, with the same key, a few seconds at most, nothing waiting for it) and adds those that can chat, marked untested: the list does not say which of them work as a coding agent, which needs tool calls over the Responses API. Embedding, rerank, reward, guard, speech, image and video models are left out by their names. If the endpoint does not answer with a list, the picker keeps the configured model alone. Once the bridge's record of which models answer knows some of them (see [Which models work](backends-and-models.md#which-models-work)), the picker lists those known to work first and marks the rest with what was found and when. abc checks them once a day while a window is open, beside its reading of the lists, and nothing waits for it. A session that opens on a model the record says is down, or not on the API Codex uses, says so in one line and names a model known to work, to pick with `/model`; the model is not changed. `/model NAME` takes any name and sends it as asked. A new session starts with the bridge's NVIDIA effort (`AGENT_BRIDGE_NVIDIA_EFFORT`) unless you give `--effort`, and a reopened one comes back with the model and effort it had.
- Sub-agents are started with `abc agent` in the window. In `abc -p` abc hands the bridge to Codex itself, with its tools approved, in every mode, so Codex never asks before it calls one. The bridge it starts reads the same settings and state folder abc does. In a session you start later in the same window (`/clear`, `/resume`), Codex starts the bridge only when the model first calls one of its tools, so its status appears then. A bridge that cannot start is one line with Codex's reason, once per session, and the session goes on without its tools.
- Sessions are kept in the NVIDIA home. `/resume` lists abc's own sessions of this folder there and the bridge's own NVIDIA jobs run in this folder, each row marked with the app that made it (`codex_exec` for a job). A job that ran in a worktree is not listed, since its folder is the worktree. A job's session opens like any other, in the window or with `--resume ID`, and keeps its own model and effort. A job still running cannot be opened: the line says the session may be in use by a bridge job and to try again when it is done. `--continue` opens only abc's own sessions. The line printed on exit is `abc --orchestrator nvidia --resume <id>`.
- When abc opens a folder on this route, Codex marks the folder trusted in the NVIDIA home's `config.toml` (`[projects.'<folder>']` with `trust_level = "trusted"`), unless that file already says otherwise. abc leaves Codex's line as it is. The bridge's NVIDIA jobs in a trusted folder then load its `.codex/config.toml` too, and start the MCP servers it names. To keep a folder untrusted, write `trust_level = "untrusted"` for it in that file first; Codex keeps it.
- Codex's own sub-agents, where they are on, work as on the Codex route: their rows, their answers in the conversation, Stop and `x`. Each row's label is the first line of its task, and the name Codex gives the sub-agent comes once its first turn has started. With the bridge's tools at hand the model often starts its helpers with the bridge's `run` instead: those are bridge job rows.
- What is not there. No images: the paste-image key says the agent takes none. No usage limits show, only the context: NVIDIA reports no plan or quota for an API key. Its free tier does refuse requests that come too close together, which ends a turn with "429 Too Many Requests"; a lighter model passed where the default model was refused, see [Known limits](known-limits.md). The context size is Codex's fallback for a model it has no data for (258,400 tokens), since NVIDIA's models are unknown to it. Codex's warning that it has no data for the model is shown once per session. `/status` names the route `nvidia` with Codex's own version.
- Where the session has the bridge: in a session started later in the same window, until the model first calls a bridge tool, `/mcp` shows the bridge as "not reported yet", since Codex has not started it yet for this one.

### Chat with NVIDIA only

To chat with NVIDIA's hosted model in abc, with no host set up:

1. Install Codex, so the `codex` command runs, and get a key at [build.nvidia.com](https://build.nvidia.com/).
2. Install abc: with the [one-line install](install.md#install-abc-with-one-line), or in a clone with `uv sync --extra chat`.
3. Set the key in the terminal you will start abc from. In PowerShell: `$env:NVIDIA_API_KEY = "<your-api-key>"`. In Bash or Zsh: `export NVIDIA_API_KEY='<your-api-key>'`. `setx`, and the steps in [Set up the key](backends-and-models.md#set-up-the-key), reach only terminals opened after them, not the one already open.
4. Run `abc --orchestrator nvidia` (in a clone, `uv run abc --orchestrator nvidia`).

The key is Codex's: abc starts Codex with it, and Codex sends it to NVIDIA. abc hands Codex the bridge itself, with its tools approved, so you do not need `agent-bridge install` or any host for this. The sessions are kept in `~/.codex-nvidia` by default, apart from your usual Codex home. The rest of what this route does is above.

### OpenRouter's free models

`--orchestrator openrouter` is the same route on OpenRouter's free models, with the bridge's OpenRouter settings: the model in `AGENT_BRIDGE_OPENROUTER_MODEL` (`z-ai/glm-5.3:free` by default), the key in `OPENROUTER_API_KEY_FREE`, and the Codex home in `AGENT_BRIDGE_OPENROUTER_CODEX_HOME` (`~/.codex-openrouter` by default). Set up the key as [Set up OpenRouter's free models](backends-and-models.md#set-up-openrouters-free-models) says, in the terminal that starts abc. What differs from the NVIDIA route:

- The locks. Before Codex starts, abc reads the key and checks that its credit limit is exactly 0, and that the model's id ends in `:free` and OpenRouter's price list, read at most 5 minutes before, says 0 for every price of it. If not, nothing starts and one line says why. A check that passed counts for those 5 minutes; after that the next message, command or `/model` switch is checked again first, so a key whose limit was raised, or a model that now has a price, is refused then. Each other model you switch to with `/model` is checked the same way first, and a paid one is refused. A reopened session whose model abc does not know sends nothing until you pick a free model with `/model`.
- The picker offers only free models the price list prices at 0, those known to work first. The OpenRouter column in the picker of a window on another agent shows today's free requests.
- Codex's own sub-agents are off on this route, since a sub-agent could name a model of its own that no lock would check.
- No images: which free models take one is not checked.

### Antigravity (`agy`)

agy cannot be started without the MCP servers its own settings name (the bridge too, where you added it) or without its own sub-agents, so an agy session has them beside `abc agent`. abc stops a turn that opens more than three of agy's own sub-agents.

With `--orchestrator agy`, a message can carry images when the agy you run offers them, as agy 1.5.27 does; with an agy without that offer the paste-image key says the agent takes no images. A reopened agy session shows its earlier messages as text only: agy does not give back their images, and a message that was only images is not shown (see [Known limits](known-limits.md)).

## Without the window

### Print mode

`abc -p "MESSAGE"` opens the session without the screen, sends the message, waits, prints the agent's answer on stdout and closes the session. It needs no window, so it also runs where the window's program is missing. With no message, a message piped in is read (`abc -p < message.txt`), as UTF-8; a message given means stdin is never read. A read of stdin still going after 2 seconds (an input left open) gets one line on stderr saying abc waits for it. `abc -p doctor` and `abc doctor -p` are refused, so the word doctor is not sent by mistake: to send it, put `--` before it (`abc -p -- doctor`). `-c` and `-r ID` reopen a session as on the screen; `-r` with no id and `--demo` are refused.

- **Permissions.** On Claude Code and agy, `-p` lets the agent act without asking, as `--dangerously-skip-permissions` does, unless `--mode` is given: any `--mode` turns that off, and `--mode default` keeps their usual approvals. On Codex and NVIDIA, `-p` starts in `workspace`, as abc does: Codex never asks and its work is held to the project folder. `--mode ask` makes Codex ask, and print mode then refuses what it asks; `--dangerously-skip-permissions` gives it full access. Whatever the agent still asks is refused with the request's first "no" option, one line on stderr each, and the turn goes on; a request that has no "no" stops the turn. A `--mode`, `--model` or `--effort` the agent refuses at the start ends the run with one line, exit 1: nothing is sent when it comes before the message, and the turn is stopped when it comes after.
- **Settings.** `-p` takes the default agent, model and effort saved with `/config`, but never the saved mode: the rule above keys on `--mode` only. It never starts again without the saved values. A start that fails with them ends with one more line naming them, exit 1.
- **A start that fails.** When you chose the agent, abc names the others and `--orchestrator NAME`, exit 1. When abc's own default did not start (see [Settings and /config](#settings-and-config)), the message goes to the next best agent, with one line on stderr saying so, and on down the list; when none starts, `abc: no agent started.`, exit 1. With `--output-format json` only the last run's object is printed. The agent started never asks less than Claude Code would have: agy acts without asking as Claude Code would have; Codex and NVIDIA run in their own default, workspace, and the line says so.
- **Commands.** `/model`, `/effort`, `/mode`, `/resume`, `/clear`, `/status`, `/usage`, `/fast`, `/rc`, `/mcp`, `/tasks`, `/config`, `/help` and `/exit` belong to the screen and are refused, with the flag to use instead where there is one. `/mcp add` and `/mcp remove` are refused too, in any case and spacing, and never sent: a change to the agent's servers needs the screen to ask first. So is a message with an `/mcp` line anywhere in it. A command the agent lists is run as the screen runs it; what it prints is the answer when it starts no turn.
- **Waiting.** The run ends when the turn has ended and no sub-agent or background task of the session still runs. While it waits on them after the turn, one line on stderr names them and says Ctrl+C stops it. A task that ends with no turn running gives the agent 2 seconds to start a turn of its own about it. Each sub-agent's answer is printed after the agent's, under a line `--- Sub-agent NAME (LABEL) ---`. On agy a bridge job that agy starts itself is not waited for: abc sees no row for it, so the run can end while the job still runs.
- **Exit codes.** 0 when every turn completed; 1 when a turn was interrupted or failed, a command was refused, a `--mode`, `--model` or `--effort` was refused at the start, a request had no "no" to refuse it with, the session did not start or ended early, or `-c` opened a new session in place of the one asked for (nothing is sent then); 2 for a missing or blank message and flags that do not go together; 130 for Ctrl+C before the run's end is decided (while the message is read, or while the agent works), which stops the turn and closes the session. What the agent had written by then is still printed, on 1 and 130 too. The output is written as soon as the run's end is decided, before the session is closed: a Ctrl+C after that says the session is closing, does not cut the close short, and leaves the code as it was. stderr carries the errors, the refusals, the waiting line and, at the end, the command that reopens the session (only when a turn ran in it, or it was opened with `-r ID` or a `-c` that found one); with `--verbose`, the steps and the session's notices too.
- **JSON.** `--output-format json` prints one object: `type` ("result"), `status` ("completed", "interrupted" or "failed"), `is_error`, `result` (the answer, or ""), `session_id`, `orchestrator`, `model`, `error` (or null), `duration_s`, `turns`, `usage` (the turns' token counts added up, or null), `refused` (the titles of what was refused) and `task_answers` (`task_id`, `name`, `label` and `text` of each sub-agent's answer).

### abc doctor

`abc doctor` checks what abc needs and writes nothing itself (Codex, asked for its version and sign-in, keeps its own helper files under its home as any `codex` command does). It runs even where abc cannot open its window, and spends no quota. One row each: abc itself (its version, where its code came from, Python, the window's program, every `abc` on PATH), the terminal, each agent (the CLI abc would start, found as abc finds it, with its version against the oldest that works and the one abc was checked on; whether Claude Code and Codex are signed in), NVIDIA's and OpenRouter's settings (each key named by its variable, set or not set, never shown; the endpoint's host and the model, with a warning when the record says that model is refused or, on OpenRouter, it is not a free one; and one row of which models work, which do not and when they were last checked, read from the record without asking the provider), the bridge each agent starts for abc's sub-agents (the checks `agent-bridge doctor` makes, on the registration the agent itself uses: a project's over the user's; for Codex, the user's config and then each `.codex/config.toml` from the project root (the nearest `.git`) down to the folder, each counting only when Codex trusts that folder, the project root or the repository root, merged as Codex merges them, and the row names the file; and whether it runs the same code as abc), the bridge's state folder, abc's settings file (not there yet, read, or what abc could not read in it), and the nesting marker. `abc doctor --json` prints the same rows as JSON.

An agent that is not set up, a bridge registration that does not work (it breaks only sub-agent jobs through that agent), a state folder that does not read and a settings file abc cannot fully read are warnings, so an install that uses one agent passes. With Claude Code not found and another agent found, its row says that plain `abc` starts Claude Code and names the option that works, such as `abc --orchestrator codex`. It fails, and exits with 1, when abc cannot start (its window's program missing, Python too old), when no agent CLI is found that runs, or when a CLI is older than the oldest version abc works with. `abc doctor` takes only `--json` and `--help`: with any other option, or after two dashes (`abc -- doctor`), the word doctor is a message.

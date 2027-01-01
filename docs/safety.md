# Safety

## What a subagent can touch

The bridge does not sandbox anything itself. It asks each CLI to, and the CLI's own rules apply.

| Backend and mode | What the bridge passes | In practice |
|---|---|---|
| `codex`, `nvidia` or `openrouter`, `read_only` | Sandbox `read-only` | Codex's own read-only sandbox: reading, no writes |
| `codex`, `nvidia` or `openrouter`, `edit` | Sandbox `workspace-write` on `cwd` and each `extra_dirs` folder | Codex may change files there |
| `codex`, `nvidia` or `openrouter`, `edit`, `worktree=True` | The same, on the new worktree, plus the repository's `.git` folder | Codex may change files in the worktree. The bridge also offers it the main repository's `.git` folder so that it can commit, but on Windows Codex's sandbox can still refuse the commit (`index.lock`, access denied; see [verification log](verification-log.md#codex-worktree-commit-on-windows)). Expect the edits uncommitted, and commit them yourself |
| `codex`, `nvidia` or `openrouter`, review with no `focus` or `prompt` | Sandbox `read-only` | Read only |
| `agy`, `read_only` | No mode flag, and an instruction at the top of the prompt: this is a read-only run, change no file | Read-only by instruction, not by a sandbox. `agy` is able to write files here: inside a Git repository the result's `files_changed` lists what changed in the folder while the job ran; outside one, check by hand after a run that matters. Shell commands run in `agy`'s own sandbox |
| `agy`, `edit` | No mode flag | `agy`'s default headless mode: it may edit files in `cwd` and `extra_dirs`, and shell commands run in its own sandbox |
| `claude`, `read_only` | Permission mode `dontAsk`, the writing tools removed (`Write`, `Edit`, `NotebookEdit`), and nobody to answer a prompt | It reads and searches, and may run shell commands that only read. It has no tool that writes a file, and a shell command that changes something is denied, unless your own Claude Code settings allow that exact command for good (see [verification log](verification-log.md#claude-modes-and-git-push)). No web access |
| `claude`, `edit` | Permission mode `auto`, and deny rules for `git push` | File edits are accepted. Claude Code's own classifier decides each shell command. There is no sandbox: a command the classifier lets through runs with your rights, network included |
| `claude`, `edit`, `worktree=True` | The same, in the new worktree | Edits land in the worktree, the main checkout stays untouched, and plain forms of `git push` are denied (see [verification log](verification-log.md#claude-modes-and-git-push)) |

Also true in every mode:

- The bridge adds `AGENT_BRIDGE_PARENT_JOB` and `AGENT_BRIDGE_PARENT_OWNER` to every subagent's environment (see [A bridge inside a bridge](#a-bridge-inside-a-bridge)).
- The bridge never commits, pushes or merges. A subagent may commit. A Claude edit job is started with deny rules for the plain forms of `git push`, because its classifier can otherwise allow a push asked for in the prompt (see [verification log](verification-log.md#claude-modes-and-git-push)); a push hidden in a script would not be caught. Codex's sandbox normally blocks network access for commands, but the `unelevated` Windows sandbox, which `nvidia` jobs use when MXC isn't available, let a direct connection out in testing. `agy` has neither rule.
- A `claude` job gets no MCP servers. A `codex` job gets none of those set up in your Codex config or in the project's `.codex/config.toml`, and no tools of your ChatGPT account, such as mail or Drive. Your Codex settings stay as they are. The server of a Codex plugin, or one set up for the whole PC, stays on. So do those in a config file the bridge cannot read, and then `model_notice` says so. Jobs on `neon` use the MCP servers registered in agy's config. Jobs on `nvidia` and `openrouter` use their separate Codex home and its config, without account tools.
- Your prompt and the files the subagent reads go to the job's model provider. For `nvidia` this is the operator of your configured endpoint. Keep private material and secrets off hosted endpoints.
- `agy` cannot ask for an approval when run this way. An action that needs one is denied, the turn ends with no reply, and the job fails with `permission_error`.
- The bridge starts `agy` with no `--mode` on purpose. With `--mode plan` or `--mode accept-edits`, every shell command needs an approval that a headless run cannot give (see [verification log](verification-log.md#agy-headless-mode)).
- For unattended edits, use `mode="edit"` with `worktree=True` on a backend that supports it. See [Edits in a worktree](#edits-in-a-worktree).

## Child environment

By default (`AGENT_BRIDGE_CHILD_ENV=trim`), `codex`, `neon`, `nvidia`, `openrouter` and `claude` jobs drop environment variables whose names look like credentials (`KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, case-insensitive). Dropped and explicitly kept variable names are logged on stderr.

Built-in exemptions kept so local tools work: `SSH_AUTH_SOCK`, `SSH_AGENT_PID`, `GPG_AGENT_INFO`, `GNOME_KEYRING_CONTROL`, `GNOME_KEYRING_PID`, `GCM_CREDENTIAL_STORE`, and `GIT_CONFIG_KEY_<n>`.

- If you use key-based sign-in for `codex` or `neon`, list that sign-in variable in `AGENT_BRIDGE_CHILD_ENV_KEEP` (comma-separated) or set `AGENT_BRIDGE_CHILD_ENV=inherit`.
- `AGENT_BRIDGE_CLAUDE_AUTH` controls which of Claude's own credentials a `claude` job gets, on top of the name filter above; the plan's sign-in token (`CLAUDE_CODE_OAUTH_TOKEN`) is always kept. The default `plan` drops `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and Claude Code's session variables. `inherit` keeps the Claude API credentials.
- The variable selected by `AGENT_BRIDGE_NVIDIA_KEY_ENV` goes only to `nvidia` job CLI processes. The bridge server drops it from every other child, including version, model and quota probes and Git worktree commands. This applies even with `AGENT_BRIDGE_CHILD_ENV=inherit`, `AGENT_BRIDGE_CHILD_ENV_KEEP` or `AGENT_BRIDGE_CLAUDE_AUTH=inherit`. abc on `--orchestrator nvidia` sends the key itself once a session is ready, in one `GET <base URL>/models` to the configured endpoint for the models the key can use; it follows no redirect, so the key goes nowhere else, and abc neither logs nor keeps it. The backend's Codex shell policy also leaves it out of the environment of the model's commands. A command may still be able to read it from where you saved it: on Windows, commands in the MXC and `unelevated` sandboxes could read a saved user variable in testing. See [Settings](backends-and-models.md#settings-of-the-api-key-backends).
- `OPENROUTER_API_KEY_FREE` is kept the same way: it goes only to `openrouter` job CLI processes and to abc's own OpenRouter route, whatever the settings say. No other abc session on any route is given it. `OPENROUTER_API_KEY` is never read and is dropped from every job and probe. Besides the jobs, the bridge and abc send the free key only to OpenRouter's own address: to read the key's limit and today's count (`GET /key`), the price list (`GET /models`) and the model check. The model check on NVIDIA sends the NVIDIA key only to the configured endpoint, one tiny request a model, and never to an address that bills by use.
- The general name filter cannot find credentials inside variable values, Git configuration or agent sockets. It does not apply to the bridge's Git worktree commands. The separate `doctor` command's version checks inherit its terminal environment.

## Edits in a worktree

`worktree=True` works in `edit` mode on `codex`, `claude`, `nvidia` and `openrouter`.

1. Before the job starts, the bridge makes a worktree from the repository's current `HEAD` commit. Uncommitted changes in your checkout are not in it.
2. It lives at `<state dir>/worktrees/<repo name>-<hash>/<job_id>`, on a new branch `agent-bridge/<job_id>`. If `cwd` was a subfolder, the job runs in the same subfolder of the worktree.
3. The job reply gives `worktree_path`, `worktree_branch` and `effective_cwd`. Inspect `git -C <worktree_path> status` to see whether edits were committed or left uncommitted.
4. A resume of that session goes back to the same worktree.

Getting the work out is yours to do:

```
git -C <worktree_path> status
git -C <worktree_path> diff
git -C <worktree_path> add -A && git -C <worktree_path> commit -m "..."   # if the subagent left changes uncommitted
git merge agent-bridge/<job_id>                                           # from your own checkout
```

The bridge never deletes a worktree or its branch. When you are done:

```
git worktree remove <worktree_path>          # add --force if it still holds uncommitted changes you do not want
git branch -D agent-bridge/<job_id>
```

Refused: a folder that is not a Git repository, a repository with no commits, `worktree=True` on `agy`, and `worktree=True` without `mode="edit"`.

## A bridge inside a bridge

Once the bridge is registered in more than one CLI, a subagent can see the bridge's tools too. An `agy` started by the bridge finds the bridge among its own MCP servers, and could start a Claude job, which could start another, and so on.

The bridge stops this at the first step. A bridge that finds itself running inside a bridge job refuses `run`:

```
nested_bridge: this agent-bridge was started inside job codex-1a2b3c4d (detected by env). A subagent may
not start further bridge jobs, so `run` is refused. ...
```

`jobs`, `cancel`, `usage` and `backends` still work there, and `backends` shows `nesting`. There is no setting to allow a second level.

How a bridge knows:

- **A marker variable.** Every subagent is started with `AGENT_BRIDGE_PARENT_JOB` set to its job id. A bridge that sees it is nested. This catches nested runs when the CLI passes the marker to its MCP servers.
- **The process tree.** The Codex CLI can limit the environment variables it passes to its MCP servers. The bridge checks its ancestors for a live owner in its database or a `python -m agent_bridge` command line. The command line also identifies bridges with separate state directories. If the process tree is unavailable, `run` retries the check and proceeds while the answer is unknown.
- **No MCP servers.** A Claude subagent is started with none, and a Codex one without those in its config, so neither has the bridge's tools to call. The checks above still stand behind this.

See the [verification log](verification-log.md#nesting-detection-checks) for what has been tested on Windows versus macOS and Linux.

What it does not cover: the database owner check needs both bridges to use the same state folder, which they do unless you set `AGENT_BRIDGE_STATE_DIR` differently per host. A parent process whose start time cannot be read is not counted as a bridge owner, so that a process id left over from a dead bridge can never lock an ordinary host out; the price is that such a parent is missed. On macOS and Linux the check reads `/proc` or `ps`; those paths have unit tests for their parsing but were not run on a real machine here.

## abc with Codex

The chat app (`abc --orchestrator codex`) sets Codex's approval policy and sandbox when the session starts, and again when you switch the mode. See [Codex: modes and questions](abc.md#codex-modes-and-questions).

- **By default Codex is never asked.** Its own commands and edits run in Codex's `workspace-write` sandbox: they may change the project folder and the temp folder, and Codex reports the network as off for them. What the sandbox blocks just fails; nobody is asked to allow it.
- **In `abc -p` the bridge's tools are approved in advance** in every mode, `ask` included, so Codex can start sub-agents through the bridge without asking. In abc's window the bridge is off, and Codex starts sub-agents with `abc agent` (see "What runs without asking" below). A sub-agent started that way is not held by Codex's sandbox: `run` accepts any folder as `cwd` and an `edit` mode, and the sub-agent then works under the rules in [What a subagent can touch](#what-a-subagent-can-touch).
- **An MCP tool of any other server** that Codex would ask about is refused in those two modes, and the transcript shows the failed call with Codex's message.
- **`--mode ask`** asks instead: Codex asks before it does something its sandbox would block. It does not ask about the bridge's tools: Codex takes that approval only when a session starts, so a session started without it could not be switched to a mode that never asks and still use the bridge. A "for this session" answer lasts until the session ends; abc never makes Codex save a rule for good.
- **Plan mode** (`--mode plan`, or a switch to it) runs Codex's own commands in its `read-only` sandbox and asks nothing. That sandbox holds Codex's own commands only. The bridge's tools stay approved in plan mode too, so a sub-agent Codex starts through the bridge is not held by it: it works under the rules in [What a subagent can touch](#what-a-subagent-can-touch), `edit` mode included. When you approve a plan, Codex leaves plan mode for the mode you were in before and carries the plan out with that mode's rights.
- **`--dangerously-skip-permissions`** starts `full-access`: Codex never asks and has no sandbox, so its commands run with your rights, network included.
- **Switching the mode** changes the approval policy and the sandbox from the next turn. The bridge's tools are approved in every mode, so a switch changes nothing about them. `full-access` can be switched to only in a session started with `--dangerously-skip-permissions`.
- On Windows, Codex's `unelevated` sandbox let a direct connection out in testing (see [What a subagent can touch](#what-a-subagent-can-touch)), so "network off" is what Codex reports, not a promise.

## abc's saved settings

`/config` saves the agent, model, effort and permission mode abc starts with (see [Settings and /config](abc.md#settings-and-config)). A mode in which the agent asks nothing and is not held to the project folder is never saved: `bypassPermissions` on Claude Code, `full-access` on Codex, NVIDIA and OpenRouter. Each route lists such modes in `Capabilities.unattended_modes`, `/config` does not offer them, and abc leaves one out with one line if the file holds it anyway, whatever its case and punctuation; a saved mode is a plain id, so nothing unseen (a space, a zero-width mark) reaches the agent's command line with it. On agy, a mode agy lists that abc does not know (today it knows `default`, `accept-edits`, `auto` and `plan`) is not offered for saving either, since abc cannot tell what it asks, and is left out with one line if the file holds it anyway. So plain `abc` never starts unasked in a mode that asks nothing: that takes `--dangerously-skip-permissions` each time. `abc -p` never takes a saved mode at all.

## The MCP servers in abc's own list

`abc mcp` keeps a list of MCP servers that every agent of abc's window can use (see [MCP servers for every agent](abc.md#mcp-servers-for-every-agent-abc-mcp-and-abc-tool)).

- **You are asked before a call, in every mode.** The question shows the server, the tool and all that is sent. "Always" is kept with a mark of the server's address or command and of the tool's own description, and ends when either changes: before a call that is not asked about, abc reads the tool anew. Input from a file is read by the window, and only from the project's folder.
- **Sub-agents use only what you ticked for them** (`abc mcp helpers`), and what you allow an editing one when it asks. Each gets a pass of its own that is good for `abc tool` and `abc key` and nothing else, and only while it is at work: with it a sub-agent cannot start, read or stop jobs, nor ask for what another agent's call gave. The files in which abc keeps a long result, or one that is no text, are in its state folder, and an agent whose sandbox lets it read your whole disk can read them there.
- **Only you change the list.** `abc mcp` needs a terminal for everything but showing it. An agent that may run any command on your PC runs as you and could get round this; the question protects you from its mistakes.
- **Keys stay out of reach of the agents and of readable files.** They are encrypted with your Windows account (DPAPI) in the state folder. The window alone uses them, and sends them only to the server they are for and to the service's own address for renewing a sign-in, never unencrypted but to this PC. In what a server says when it fails they are masked. A program that runs as you can ask Windows to decrypt them, as with any store of this kind.
- **Addresses have to be https**, but for a server on this PC.
- **A server that is a program** is started in your home folder with the variables you gave it and none of abc's own. It is taken from the PATH and never from the project folder, nor does it start there, as Python and npx take files from the folder they start in. It runs with your rights, as any program you start.
- **What a server writes is marked** as its own words, not orders, in descriptions and results. A model can still be misled by such text, which is one more reason for the question.
- **What an agent reads from a server** goes to that agent's own provider, as everything in the conversation does.

## abc and the agent's MCP servers

`/mcp add` and `/mcp remove` (see [The agent's own MCP servers](abc.md#the-agents-own-mcp-servers-mcp-add-and-mcp-remove)) change a file the agent reads at its next start, so they keep three rules.

- **Only through the agent.** abc runs the agent's own command or call (`claude mcp add-json` and `claude mcp remove`, Codex's `config/value/write`, `agy mcp add` and `agy mcp remove`) and never edits a config file itself. It never runs `claude mcp get`, `claude mcp list` or `codex mcp add`.
- **Asked each time.** Nothing is written before the agent has said what it would do, abc has shown it, and you have answered Yes. No is the first answer and the default, Esc is No, and a number typed ahead picks nothing. A change asked about is good for one Yes; it is dropped at the next `/mcp`, at a session switch and at the end, and when the agent asks for something first.
- **Secret values are never shown or kept.** Every environment value, header value (and each word of one), and a URL's user-info, query values and fragment are shown as `****` in every line abc draws, the agent's own lines included, also where the agent writes them percent-decoded or JSON-escaped. In an agent's own line a value under eight characters is masked only where it stands alone, so `probe1` stays readable beside `DEBUG=1`. A URL whose password cannot be told from its host (an `@` after the host part) is refused before anything is shown. A value of eight or more characters typed again in the command, its arguments or the URL is shown as `****` there too; a shorter one (`1`, `true`) is not, so what will run stays readable, and a secret typed only as an argument is shown as typed. An agent's own text in a line is cut at 300 characters. A message with an `/mcp` line anywhere in it is never saved in the prompt history, queued, steered or sent to the agent, and print mode refuses it. A message whose `/mcp` and the word after it are on two lines is held the same way. A live check's wire log gets a placeholder for Codex's config replies and the value written, and for Claude Code's list of servers, and only the code of an error to those calls. On Claude Code the entry goes on the command's input, never on its command line. On agy a batch file (`agy.cmd`) is refused as the program for these commands, as cmd.exe would read the values on its command line.

The name `agent-bridge` is refused: the bridge's own entry is written by `agent-bridge install`, which knows what it needs.

Two limits remain. agy's own command takes secret values only on its command line, so other programs you run can read them while it runs, and the question says so. Codex and agy keep secret values in plain text in their own files (`config.toml`, `mcp_config.json`), as their own commands do.

## abc and pasted images

An image pasted into abc's prompt (see [Images](abc.md#images)) is held in the window's memory only, and is dropped when the window closes. abc writes none to disk: the prompt history keeps the text with its marks, not the image. It is sent only to the agent of the window, as part of the message whose text marks it. The Codex route writes each image of a message to a temp file (`abc-image-*` in the temp folder) for Codex to read, removed when abc closes Codex: at exit, not at `/clear` or `/resume`. A window that is killed leaves them there. abc only reads the clipboard, and only when you press the key; it never writes to it.

## abc's shell commands, model list and stop requests

- **`!command` runs with your own rights.** It is your command, so no agent's permission mode or sandbox applies to it. Its output goes to the agent, and so to the agent's provider, with your next message: do not use it for a command that prints a password or a key. The command itself is kept in the prompt history.
- **`chat/models.json`** in the state folder keeps the names of the models each agent offered and the limits last read, for the model picker. It holds no conversation and no key.
- **The check for newer versions.** Once a day, while a window is open, abc asks npm's registry (`registry.npmjs.org`) for the latest version of Claude Code and of Codex, and keeps the answer in `chat/versions.json`. The request says nothing about you or the PC beyond the address any web request shows. `/update off` stops it. Nothing is installed unless you type `/update` or have set `/update always`.
- **The public scores.** Once a day, while a window is open or beside a job a bridge was asked for, abc or the bridge reads two public tables of model scores from Hugging Face (`datasets-server.huggingface.co`), the same for everyone, and keeps them in `chat/scores.json`. The request says nothing about you, your plans or your jobs. `/update off` stops this too, and so does `AGENT_BRIDGE_REFRESH=off` for the bridge; the scores held then stay.
- **The plans' model lists.** Once a day, beside a job, the bridge also asks Claude Code, Codex and agy what models they offer, unless one of the two switches above is off. It starts each CLI for a few seconds as reading the quota does, sends no message and uses no quota. agy, as each time it starts, starts the MCP servers in its own settings and writes their tool texts to its own folder again.
- **Nothing that bills by use.** Where Codex is signed in with an API key, or the `nvidia` backend is set to a host other than NVIDIA's own or this network's, a bridge job there is refused before it starts. You allow it by adding `"paid": ["codex"]` (or `"nvidia"`) to `chat/config.json` in the state folder; no tool argument does. OpenRouter bills by use, so the `openrouter` backend runs free models only, behind three locks (a key whose credit limit is 0, that limit read before every job, a free model priced at 0 in the live list): see [Set up OpenRouter's free models](backends-and-models.md#set-up-openrouters-free-models). `"paid": ["openrouter"]` changes nothing. Claude Code jobs are kept off API keys unless you set `AGENT_BRIDGE_CLAUDE_AUTH=inherit`, which is your yes for them.
- **`stops/`** in the state folder holds an empty request for each bridge job you stop from abc on Antigravity. The bridge running the job takes it within half a second. Any program that can write to the state folder can ask for a stop the same way.
- **Switching to another agent** sends that agent's provider the handover of the conversation, as `--carry-on` does, and one line says so the first time.
- **The next-message guess by NVIDIA** (Codex, agy and NVIDIA windows, off unless you turn it on in `/config`) sends NVIDIA your last message and the end of each reply, scrubbed of what looks like a key and cut short, with your NVIDIA key; nothing goes after a turn that the work record would cut to your own message (one that read a secrets file or used a connector, and on agy also one that used any tool but a read, an edit or a command), and nothing of it is logged or stored.

## abc's work record

abc keeps a record of what each conversation worked out (see [abc's work record and `abc recall`](abc.md#abcs-work-record-and-abc-recall)). What that means for safety:

- **It stays on this PC.** The record is one file, `record.db`, in the state folder. abc sends it nowhere. It is a plain file: `abc recall` answers only from the calling session's own conversation, but a model that goes looking in the state folder can read all of it.
- **Only abc writes it**, from what the session's own events say, and only once `abc migrate --apply` has made the file. No model writes to it and no model call is made for it. `"record": "off"` or `--record off` stops new writes; when the settings file cannot be read the record is off for that start.
- **What is left out.** A turn that used Gmail, Google Drive, Google Calendar or a browser, or that read a file that usually holds secrets (`.env`, keys, credential files), keeps only your own message. On agy the rule is wider, since abc sees less of what agy's tools do: a turn that used anything but a file read, a file edit or a command keeps only your message, and after agy hands work to a sub-agent, a workflow, a timer or an MCP tool, every later turn of that session does too. Every text is scrubbed of the common shapes of secrets before it is stored. Both checks go by names and shapes and are not perfect (see [Known limits](known-limits.md)).
- **What reaches a provider.** The answer of an `abc recall` a model runs (a few entries, about 2,000 characters), as any command output does. After a fresh start or a carry-on, also what abc finds in this conversation's record for each message you send (up to about 8,000 characters), with that message. Nothing else. On agy the providers are Google, whatever the model, and the model's maker when that is not Google (Anthropic for a Claude model, OpenAI for a GPT one). Carrying a conversation on to another provider (`abc --carry-on` between Claude Code, Codex and agy) sends the handover, and later whatever `abc recall` finds, to the new provider. One line says so the first time the conversation goes to a provider it has never been on: abc decides it each time it files a session, a sub-agent or a bridge job under the conversation, or one of them names another model or backend (an agy session switched with `/model`, or reopened at another model), and says it before your next message goes. Where abc cannot tell which provider it is, it says so every time, and it decides the same way when the record can be read but not written. The line warns and blocks nothing. `"record_share": "off"` gives Codex's sub-agents and bridge jobs nothing; Claude Code's own sub-agents have the session's own id in their shell, so their `abc recall` still answers from the conversation (see the known limits).
- **Read-only bridge jobs start without asking,** where the agent has the bridge: in the window that is Antigravity, which cannot start without it. In a mode that asks, abc itself says yes to the main agent's start of a bridge job that only reads, in the session's own folder, as Claude Code does for its own sub-agents. What the job is told and reads goes to that model's provider. It still asks for a job that can change files, goes on with an earlier job, names another folder, or uses any other option. On Antigravity "read only" is an instruction the bridge checks afterwards, not a sandbox (see above).
- **One command runs without asking.** On Claude Code, in a mode that asks before commands, abc itself allows a Bash command that is exactly one `abc recall` lookup: one quoted question or `--id N`, with no second command, redirect, variable or substitution. It only reads this conversation's record. Anything more is asked about as before, and so is a lookup through the PowerShell tool. On the other agents abc adds no approval. On agy, in a mode that asks, a lookup is asked about as any command is; `abc -p` on agy lets the agent act without asking unless `--mode` is given (see [abc -p](#abc--p)), so there a lookup runs as any command does.
- **agy reads it too.** agy's shell gets abc's `bin` folder first on its PATH and its own session id (`ANTIGRAVITY_CONVERSATION_ID`), so `abc recall` there answers from that session's conversation. agy's own sub-agents are given nothing: abc does not file them.
- **Deleting.** `abc record delete ID` or `--all` deletes after asking, and what is deleted is overwritten in the file. A conversation not used for 90 days is deleted the next time abc writes to the record.

## Your keys: `/private`

`/private` and `abc key` keep secrets that your agents' commands need (see [Keys for your agents' commands](abc.md#keys-for-your-agents-commands-private-and-abc-key)).

- **The agent never gets the key.** What you paste on that screen goes to abc's own process and into Windows' encrypted store (DPAPI) in the state folder. It is not in the conversation, the prompt history, the work record, the trace or any log. A message with a line that starts with `/private` is never sent to an agent, nor kept.
- **You are asked before a command gets one, in every mode,** and see the folder, the program, the files the command names and the command itself. What abc says stands first and further left, so that the agent's words cannot pass for it. "For this chat" and "always" are kept with a mark of all of these and of the contents of the program and the files the command names, and they end when you take the key out or run `abc key ask NAME`. abc looks at the mark again after your yes, so a file changed while you read is asked about anew.
- **abc runs the program itself,** outside the agent's sandbox and with your rights. The program is taken from the PATH and never from the project folder by its bare name. Only that program has the key in its environment, and it gets none of the other keys abc knows of, such as those for NVIDIA and OpenRouter. A folder or a program on another PC (`\\server\...`) is refused.
- **What it prints is blanked,** in plain text and as JSON, in a web address, in hex, base64 and UTF-16, and when it is broken over lines. A program can still send a key away, write it to a file, print a part of it or change it beyond recognition.
- **A key an agent asks for** (`abc key need`) goes from your paste into the file or the store, by abc and not by the agent. The question names the file, says that an agent which reads that file sees the key, and says so when Git would take the file into a commit. The file has to be in the project folder. A key is never pasted on the phone: from there you can refuse the question. When abc keeps the key already, no paste is needed, and a yes from the phone writes it into the file.
- **A sub-agent that only reads gets no key.** A command ends with the conversation or the sub-agent it is for, and when you stop the turn.
- **The store opens to your Windows account.** An agent that runs without a sandbox runs as you, and if it set out to decrypt the store, it could. This protects you from a key in the wrong place and from an agent's mistakes, not from a program that means harm.

## The private chat

The chat on `/private` is with a model on this PC (see [The private chat](abc.md#the-private-chat)).

- **Nothing of it leaves the PC.** abc runs Ollama's server itself, on a port of this PC alone, with Ollama's cloud models and web search switched off, and asks no model that Ollama marks as one of its cloud. The model has no tool that reaches a network.
- **Nothing of it is kept.** The conversation is in the memory of abc, the window and Ollama's server, and ends with them. It is not in the work record, the trace, the prompt history or what goes to Discord, and your agent does not see it. Ollama's own log of requests is switched off. abc does not control what else Ollama writes on this PC; after a chat with a made-up key, that key was in none of the files it had written. Windows can put memory into its page file, as it can for any program.
- **It changes nothing without your yes,** and has no tool that runs a command or deletes. What a file or a letter says to the model can lead it to propose a change, so read the change: that is the lock. You see it as it will be made. Only a long value that you wrote yourself is shown by its ends; one that comes from a file is shown whole, with the file's name.
- **Ollama is a program you trust.** abc does not check what its server does on this PC.

## Questions to several free models: `/ask`

- **Free models only.** OpenRouter's stand behind the same locks as its jobs: the key's credit limit has to be 0, and the price list has to say 0 for the model. No other service than NVIDIA and OpenRouter is asked.
- **What is sent** is the question and the files named with it, each by its name from the project folder and not by its whole path. No conversation, no other file. A file that usually holds secrets is refused, also when a link leads to it.
- **You are asked.** A question of the agent in abc's window is shown to you with its files each time, in every mode, and can only name files inside the project folder. Outside the window `abc ask` is a command like any other: whether an agent there may run it, its own rules say. Before your own first question abc says once that a free service may keep and use what it gets.
- **A sub-agent cannot ask.**
- **The answers are data.** They are given to the agent as such, not as orders, with a `>` before each line, so that no answer can pass for a message of yours.

## abc's own sub-agents and pages

- **A job that reads cannot write.** It runs in the CLI's own read-only mode, and abc refuses whatever it asks. On Antigravity "read only" is an instruction and a refusal of every ask, not a sandbox. A job that edits asks you, in the window.
- **What runs without asking.** In a mode that asks, abc itself allows the lead's `abc agent` commands to list, read, message and stop jobs, to list the models, and to start a job that only reads files inside the window's folder; `abc page` of a page this window has kept already; and `abc skill`, which prints one of your own skills. The whole command must be that and nothing more. Some are let through because abc's window asks you itself: `abc agent take` and `undo`, `abc tool`, `abc key` (`list`, `run`, `result` and `need`; `add`, `remove` and `ask` are yours alone), and `abc ask`. A file named to `abc tool` or `abc ask` must be inside the folder. The same rule lets a sub-agent run `abc skill`, `abc tool` and `abc key`, even one that only reads; what `abc tool` and `abc key` may then do, the window decides each time. abc asks you for a job that edits, a file outside the folder, a file that usually holds secrets, a pattern of files, and a page not fetched yet.
- **Your connectors stay out of its reach.** A sub-agent does not get the MCP servers you set up in Claude Code or Codex, nor the connectors of your ChatGPT account; a job on Codex does not start when Codex does not say which servers it has. On Antigravity they are there, and it asks for each use unless your own settings there allow the tool.
- **Where it goes.** What a job is told and reads goes to the provider of the model that does it.
- **The way in.** The window listens on 127.0.0.1 only, on a port of its own, and answers only with that window's token, which the lead gets in its environment; a sub-agent gets a pass for your MCP servers and keys alone. A lead or an editing sub-agent that cannot reach it (NVIDIA, OpenRouter) leaves its requests in `.abc-agent/` in the project folder, kept out of Git and removed at the end.
- **A page is fetched from public addresses only,** checked again at each redirect, with nothing about you in the request. Its text is given to the agent marked as data.

## Work in stages: `/run`

- **No command runs that you have not seen.** abc shows all commands of a folder's `abc.md` and contracts before the first run, and each that is new or changed after that. What you agreed to is kept in abc's own state folder, never in the project, so a folder from somebody else cannot bring your yes with it.
- **The commands run as you,** outside any sandbox, as if you had typed them. Your yes is to the command's words. The program behind them can change without a new question, unless the command gets a key: then abc also asks when the program or a file it names has changed.
- **An agent's stage writes in its own folder,** by the same rules as any sub-agent that edits. Beyond that it reads the files its contract says come in; whatever else it wants to do, it asks you. If a later command runs something an agent wrote, put `stop` after that agent's stage and look at it first.
- **A check runs right after its agent,** as you and outside any sandbox, in the folder that agent has just written in. A test that starts the agent's code runs it, as when you test an agent's work by hand. An agent that changes the check itself, or the contract, has failed, and abc asks you again before that check runs another time. For a check that must not be touched by what the agent wrote, keep it outside the stage's folder.
- **A `stop` holds.** When nobody is there to answer, the run ends at it, and the next one asks again before it goes on.

## abc on Discord

Off unless you set it up ([From your phone](abc.md#from-your-phone-discord)), and then only for a chat you put there with `/rc`. It is the one part of abc that sends a conversation anywhere but to the agent's own provider: what you write on the phone, the beginning of what you type in the window, the agent's answers, what it asks leave for (a command whole, an edit by the names of its files) and the names of its jobs pass through Discord. They stay in the chat's thread until the chat is taken off, which deletes the thread. What Discord itself keeps of deleted messages is Discord's to say.

- **Out only.** abc connects to `gateway.discord.gg` and `discord.com`, and opens no port.
- **One account.** `abc discord on` saves the account of the server's owner, once you say that its test message reached you. Messages and presses count only from that account, and only in the thread of that chat. With the bot in a second server `/rc` refuses, as others may be in it. Whoever has your Discord account can write to the agent: turn on two-factor sign-in there.
- **No more rights than the window.** What asks in the window asks on the phone; a session started without permission prompts asks in neither.
- **The bot's key** is read from `ABC_DISCORD_TOKEN`, taken out of abc's own environment at the start, and left out of every job of the bridge's. No line, error or log holds it, and it is sent to Discord alone. As a variable of your Windows account it can be read by any program you run, an agent's shell commands included. A key that got out is made worthless by **Reset Token** on the bot's page.
- **Left out of what is sent:** diffs, and what looks like a key (see [Known limits](known-limits.md) for what that misses).

## abc's saved results and its counts

- **Big command results** that abc shortens for the model are kept whole under `results/` in the state folder, as plain text, never outside it. Each is deleted 30 days after it was kept, when a window of abc opens; delete the folder yourself to be rid of them sooner. `"codex_results": "whole"` and `"claude_results": "whole"` stop the shortening and the saving.
- **The Codex hook** that does this is run by Codex only after you trust it in Codex's own `/hooks` screen. abc never trusts it for you and never tells Codex to skip the check.
- **Tracing** keeps counts only, in the table `trace_events` of `bridge.db`: tokens, calls, sizes, the route and model, and a short hash of the project folder. Never a prompt, a reply, a command, a path or a file's name; the writer refuses anything else. It is sent nowhere. `"tracing": "off"` stops it.
- **abc's tool server** (`abc-tools`) is a trial and off by default. With it on, two of its tools are approved in advance, and a review found faults in that which are not fixed (see [Known limits](known-limits.md)). Leave it off where that matters.

## abc -p

`abc -p` (print mode) has no screen to ask on. On Claude Code and agy it therefore starts the session as `--dangerously-skip-permissions` does by default: the agent acts without asking. Any `--mode` given turns that off, and `--mode default` keeps their usual approvals. On Codex, NVIDIA and OpenRouter it starts in `workspace`, as abc does: Codex never asks, and its own commands and edits are held to the project folder by its sandbox. `--mode ask` makes Codex ask, and print mode then refuses what it asks; `--dangerously-skip-permissions` gives it full access, with no sandbox. Whatever the agent asks is refused, one line on stderr each, and a request that cannot be refused stops the turn. `--dangerously-skip-permissions` with a `--mode` still skips approvals, as it always does. A mode the agent refuses at the start ends the run, exit 1, so it never runs in a mode it was not given.

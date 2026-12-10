"""Drive one real Codex session through the chat adapter and print every event.

Run from the checkout:  uv run python scripts/live-checks/chat_codex_session.py [--model M] [--effort low]
                        [--cwd <empty folder>] [--mode workspace|ask|plan|full-access] [--no-isolate-bridge]
                        [--switch] [--plan] [--job] [--stop] [--steer] [--commands] [--review] [--reopen]
                        [--sessions] [--sub-agents] [--nvidia]

Not part of the test suite. It starts the real `codex app-server --stdio` once, in a throwaway working
folder, with `AGENT_BRIDGE_STATE_DIR` set to a temp folder, and does in order:

1. start-up: `SessionReady` with the models, the session id, the version and the mode asked for
   (`--mode`, the adapter's default when not given; `--mode full-access` starts the session with
   `skip_permissions`, as `abc --dangerously-skip-permissions` does, so Codex runs with no sandbox);
2. one short turn at the effort given (low by default): a one-word reply. In a mode that never asks, no
   `ApprovalRequested` may arrive; in `ask` mode one that does is answered No;
3. a usage refresh after the turn (the context meter and the plan's limits);
4. with `--switch` only (off by default): `set_effort` to another effort the model offers, `set_model` to
   another listed model and back (skipped when only one is listed), and `set_mode("ask")` and back to the
   starting mode (`workspace` and back when the session started in `ask`). Each must come back as a
   `StateChanged` with what was asked, Codex's own `thread/settings/updated` that follows must hold the same
   model, effort, approval policy and sandbox as the adapter (read from the wire, never printed), no
   `CallFailed` may come, and one short turn after the switches must complete;
5. with `--plan` only (off by default): a small `notes.txt` (one line, `walnut`) is written in the working
   folder (the step is skipped as failed when one is already there), the session is switched to `plan`
   (unless it started there), and Codex is asked to plan adding one line, `PLAN_LINE`, to it. Once the
   `kind == "plan"` approval comes (a question on the way is sent no answer) it is answered yes. It checks
   that the plan cannot be edited, that exactly one `TurnEnded` comes for the whole thing and it is completed,
   that the file then holds the line, that a `StateChanged` goes back to the mode the step started in
   (`workspace` when the session started in plan), and that no `CallFailed` came. A request Codex makes while
   carrying the plan out is allowed only when it names `notes.txt`;
6. with `--job` only (off by default, and refused with `--no-isolate-bridge`): the adapter is given the temp
   bridge state folder as `bridge_state_dir`. Codex is asked to call the bridge's `run` once, waiting, with a
   long, harmless prompt for `JOB_BACKEND` and `JOB_MODEL`. It checks that the task row starts with its name,
   backend and model, that the job id comes from the job's log while the call is still open, that a
   `progress` with an activity line comes, and that `stop_task` on the row ends it `stopped`; then the turn
   ends (Stop is sent if it does not). A second run with no `wait_seconds` must give its job id, and that job
   is left running. A third turn asks for a run with no `wait_seconds` followed by a long answer; once the
   task's job id is known, while the turn still runs, Stop is sent: the turn must end `interrupted` and the
   task `stopped` (Stop cancels the jobs the stopped turn started). After close it checks that close sent no
   `CallFailed` and that, within a few seconds, no job of the session is left `queued` or `running` in the temp folder's `bridge.db` (opened read-only).
   Spends a little of the Claude plan as well;
7. with `--stop` only (off by default): a turn that runs a long, harmless command (a Python one-liner that
   prints `1` and then sleeps, for `STOP_NUMBER` seconds, a number found nowhere else), stopped once the
   command's row has started, its process is seen running and a `command_output` event for it has come
   (or after 30 seconds without them). It checks that the output arrived before the stop was sent, that
   the turn ends `interrupted`, that no result
   is shown for the stopped command then or later, that no `CallFailed` arrives, that a following short turn completes,
   and that a few seconds later no process whose command line holds `STOP_NUMBER` is left. On Windows the
   processes are listed with a PowerShell `Get-CimInstance Win32_Process` query, whose own command line does
   not hold the number. If Codex asks before running the command, the request is allowed only when it is
   that command. Needs the `py` launcher;
8. with `--steer` only (off by default; three more turns, so a little more of the Codex plan): (1) a turn
   asked for a long list, and once its text streams a message sent into it with `steer()` asking for the
   single word `STEER_WORD`: a `SteerDelivered` must come for it, the reply must end with that word, and the
   turn must complete; (2) the same long turn, with a steer and then Stop at once: the turn must end
   `interrupted`, a `SteerReturned` with the reason `stopped` must come before its `TurnEnded`, and no
   `SteerDelivered` for it; (3) in mode `ask` (switched to and back when the session is in another mode),
   Codex is asked to write a file with a shell command in a new folder under the home folder (outside both
   the project and the temp folder, which its sandbox lets it write; the folder is removed after), and the
   command's approval is answered No with a message asking for the single word `NOTE_WORD`: the reply must
   end with that word, the message must be shown once as a notice, the file must not exist, and no
   `CallFailed` may come in the whole step. Any other approval in the step is answered No.
9. with `--commands` only (off by default; three more turns and one compaction): `run_command("rename",
   SESSION_NAME)` must bring a repeated `SessionReady` with that name before the `Notice` that says it. A turn
   asks Codex to remember `COMPACT_WORD`; `run_command("compact")` must then write `thread/compact/start` once
   (counted from the wire log, never printed) and be exactly one turn, started and completed, with the line
   that it is compacting first and the line that it compacted after, and a `UsageUpdated` with the context
   during it; a turn after it must recall the word. Then a turn asked for a long list, and once its text
   streams `run_command("compact")`: it must raise `Busy` with `COMPACT_WAIT`, write nothing, and the turn
   must complete by itself (not `interrupted`). No `CallFailed` may come in the step.
10. with `--review` only (off by default, and refused with `--cwd`; one review turn): before the session
   starts, the new temp working folder is made a Git repository with `git` (`make_review_folder`): one file,
   `REVIEW_FILE`, committed with a made-up identity passed as `-c user.name=... -c user.email=...` and with no
   system or global config of the machine's read, then changed and left uncommitted. After the other steps,
   `run_command("review", "")` must write `review/start` once (counted from the wire log, never printed) and be
   exactly one turn, started and completed, opening with the line `REVIEWING`; the review's text must arrive as
   one non-empty message, and that text must appear in no other row of the turn. Then
   `run_command("review", REVIEW_NO_BRANCH)` must write nothing and give one `Notice` with the line
   `NO_BRANCH`. No `CallFailed` may come in the step.
11. with `--reopen` only (off by default, and refused with `--no-isolate-bridge`; three more turns): before the
   first session closes, one more turn asks Codex to remember `RECALL_WORD`. After it is closed, a second
   orchestrator reopens it with `resume` and the same temp bridge state folder: `SessionReady` must carry the
   same session id, the `SessionHistory` that follows must hold that turn's message and Codex's reply, and a
   turn must recall the word. A turn then asks for one call of the bridge's `usage` tool: it must complete
   with no approval asked, and a new bridge process must have registered itself in the temp folder's
   `bridge.db` (read-only) since the reopening, which proves the reopened session's bridge got the temp state
   folder. While the second is open, a third orchestrator asked to reopen the same session must end its
   start `failed_to_start` with the line saying it is open in another window. After the second is closed, a
   fourth started with `continue_last` must reopen the same session id, and is closed at once.
12. with `--sessions` only (off by default, and refused with `--no-isolate-bridge`; four more turns, run before
   `--reopen`'s): a turn asks Codex to remember `RECALL_WORD`. `new_session()` must bring a `SessionReady` with a
   new id, and a turn there must not know the word. `list_sessions()` must bring a `SessionList` holding the first
   session with the message to remember as its preview, and marking the fresh session as the current one.
   `open_session()` with the first id must bring a `SessionReady` with that id, then a `SessionHistory` holding
   the message, and a turn there must recall the word. The temp bridge state folder's `bridge.db` must exist, and
   every `thread/start` and `thread/resume` the adapter wrote must have carried the bridge's config with the temp
   state folder (counted from the wire log, never printed). Then `open_session()` with an id no session has must
   end in one `CallFailed("open_session")` with the line for no such session, and a turn after it must still
   recall the word, with no `SessionReady` of another id. No other `CallFailed` may come in the step.
13. with `--sub-agents` only (off by default; five more turns, each starting one or two of Codex's own
   sub-agents): a turn asks Codex to start one sub-agent that runs a short, harmless command (`SUB_COMMAND`) and replies with
   the single word `SUB_WORD`, and to wait for it. It checks that a task row with `activity` set started for
   it (`kind` `agent`, `backend` `codex`, a label and a model), that its work came as `TaskActivity` events
   (its command among them), that no plain `Activity` of its command reached the conversation, that one
   `TaskAnswer` holding the word came for it, carrying the sub-agent's nickname, that its row had that nickname
   before it ended (an update with the name while it was `started` or `progress`) and ended `finished`, and that
   the turn completed. Then a turn asks for one sub-agent that runs a long, harmless command
   (`SUB_SLEEP`, a Python one-liner sleeping `SUB_NUMBER` seconds, a number found nowhere else); once its
   command has started and its process is seen, Stop is sent: the turn must end `interrupted`, the row must
   end `stopped`, and a few seconds later no process whose command line holds `SUB_NUMBER` may be left (the
   processes are counted as for `--stop`, never printed). Then a turn asks for two sub-agents at once, one
   running a long command (`SUB_SLEEP_X`) and one a short one; once the long one's process is seen, that
   sub-agent is stopped with `stop_task` (x on its row): its row must end `stopped`, no process of its command
   may be left, the turn must show the one line that told Codex, the stopped sub-agent must not be given work
   again, the other must run to its end, and the main turn must then complete by itself (untold, Codex was
   recorded waiting for the stopped one and sending it the task again before its turn could end). Then a turn
   asks for one sub-agent that the main agent does not wait for (`SUB_ASK_NOWAIT`): the turn must complete with
   the sub-agent still running, `new_session()` must then raise `Busy` with the line that counts one sub-agent,
   the sub-agent's `TaskAnswer` and its row's end must come with no turn open and no `Activity`, and after
   that `list_sessions()` must bring a `SessionList`. No `CallFailed` may come in the step. Last of all, and
   only without `--reopen` (whose session must end with a whole turn): a turn starts a sub-agent with a long
   command (`SUB_NUMBER_EXIT`), and once its process is seen the session is closed with the turn open; no
   process of that command may be left after the close. An approval in the step is allowed only for one of
   its own commands. Needs the `py` launcher.

`--isolate-bridge` (on by default) gives the bridge server that Codex starts a temp state folder, through the
adapter's `bridge_env`, so it never opens the real one. When the session lists an `agent-bridge` server, the
check "the bridge opened the temp state folder" proves it: the server makes its database there. With
`--no-isolate-bridge` the bridge server uses the real state folder, as it does in everyday use.

`--nvidia` (off by default, refused with `--no-isolate-bridge` and with `--job`, whose jobs are Claude's) runs the
same session and steps on the NVIDIA route (`NvidiaOrchestrator`), which spends NVIDIA's hosted model only:

- Isolation comes first. The route's settings are the bridge's own with a new temp folder as the NVIDIA home, and
  the bridge abc hands over gets, through `bridge_env`, the temp state folder, that home, and
  `AGENT_BRIDGE_CODEX_BIN`, `AGENT_BRIDGE_CLAUDE_BIN` and `AGENT_BRIDGE_AGY_BIN` pointing at paths that do not
  exist, so a job the model starts fails at once and never loads a real CLI's config. The adapter starts nothing
  unless the config it will hand over carries all five (`GatedNvidia`). Every `thread/start` and `thread/resume` is
  checked for them just before it is written, never printed: one that lacks one is not written at all (the start,
  or the switch, fails with the guard's line), and once one was held back nothing more is sent. The wire is
  checked for them as well, after the write.
- Before the session, a start whose settings name a key variable that is not set must end `failed_to_start` with
  the line naming it and start no process.
- At start-up, one model must be listed, the configured NVIDIA model; images must not be offered, and a message
  with an image must be refused with `Unsupported` before anything is written; the session must list
  `agent-bridge` and it must reach `ready`.
- The first turn is checked as on the Codex route, and Codex's warning that it has no data for the model must be
  shown at most once in it. A second turn asks for the bridge's `usage` tool: `agent-bridge.usage` must complete
  with the tool's own reply (a failed call does not count) and no approval asked, the bridge's database must be
  in the temp state folder with the bridge registered in it, and the warning must not be shown again.
- The steps given run as on the Codex route, with what differs handled in the step: `--switch` has one model, so
  the model is not switched; `--reopen`'s second window must be refused with this route's line
  (`IN_USE_AT_START`); `--sub-agents` asks for Codex's own sub-agents by tool name (`NV_SPAWN`), since the model
  often starts its helpers with the bridge's `run`, and has each task end with a note to run its command as
  written (`NV_AS_WRITTEN`), since the model was seen to shorten the long sleeps or refuse them; the first
  sub-agent's row must carry the first line of the task the main agent gave it (read from the wire, never
  printed) as its label; `--review` then sends one short turn, which must complete, since Codex resends the
  saved history with each turn and NVIDIA refuses some items Codex saves (an approved plan's was one).
- NVIDIA's free tier refuses requests that come too fast (429), so on this route a new turn, and a command that
  starts one (`NV_TURN_COMMANDS`), waits until `NV_PACE` seconds after the last turn ended, and `--plan` waits as
  long before it says yes, since yes starts a new Codex turn at once; what is sent into a running turn goes at once.
- Last, every `thread/start` and `thread/resume` must have carried the isolation variables, and the real homes
  must be as they were at the start (`RealHomes`, read before any temp folder is made). Each home is read at its
  default place (`~/.agent-bridge`, `~/.codex`, `~/.codex-nvidia`) and, when it differs, where this environment
  sets it (the bridge's state folder as `Settings.from_env()` gives it, `CODEX_HOME`, the NVIDIA home as
  `Settings.from_env()` gives it): the size and modification time of `bridge.db` and of its `-wal`, `-shm` and
  `-journal` files, whether each exists (none is opened), the names, sizes and times of the `rollout-*.jsonl` files
  under the `sessions` folder of every Codex and NVIDIA home (never read), and each NVIDIA home's folder time and
  its `config.toml`'s, each kept by its absolute path so that two homes holding a file of one name never hide each
  other. A failed check says which of them changed (a count for the session files; the files of a home's own
  default folder by name, any other's by full path). Only a file that is not there counts as absent: a home that
  cannot be read at the start is one FAIL line and nothing starts, and one that cannot be read at the end is a
  FAIL line too. A run that ends early still compares them: one that ends with an exception prints them and the
  exception goes on, and one that returns early exits with 1 when one failed. Another
  session of the bridge, or of Codex, running meanwhile changes these files too: a FAIL then needs a look at what
  else ran.

It prints the adapter's events only. It never prints the wire, the `account/read` reply (it holds the
account's email) or any environment variable. Prints PASS or FAIL for each check and exits 1 on a
failure. Spends a little of the Codex plan; with `--nvidia`, a little of NVIDIA's hosted model only.
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from agent_bridge.chat.codex import (  # noqa: E402
    COMPACT,
    COMPACT_WAIT,
    COMPACTING,
    DEFAULT_MODE,
    MODES,
    NAMED,
    PLAN,
    TOLD,
    RESUME_REFUSALS,
    SANDBOX_POLICY,
    CodexOrchestrator,
    jobs_running,
    mode_after_plan,
)
from agent_bridge.backends.nvidia import resolve_nvidia_model  # noqa: E402
from agent_bridge.chat.codex_children import task_label  # noqa: E402
from agent_bridge.chat.codex_review import NO_BRANCH, REVIEW, REVIEWING  # noqa: E402
from agent_bridge.chat.contract import (  # noqa: E402
    Activity,
    ApprovalRequested,
    Busy,
    CallFailed,
    ImageAttachment,
    Notice,
    SessionEnded,
    SessionHistory,
    SessionList,
    SessionOptions,
    SessionReady,
    StateChanged,
    SteerDelivered,
    SteerReturned,
    TaskActivity,
    TaskAnswer,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.nvidia import IN_USE_AT_START, NO_IMAGES, NO_KEY, NvidiaOrchestrator  # noqa: E402
from agent_bridge.config import Settings, default_nvidia_codex_home  # noqa: E402

T0 = time.monotonic()
# The --stop command prints 1, then sleeps this many seconds: a number unlikely to be in any other process's
# command line. The 1 is the output that must arrive while the command runs.
STOP_NUMBER = "4817.29"
STOP_COMMAND = f'py -c "import time; print(1, flush=True); time.sleep({STOP_NUMBER})"'
# The line the --plan step asks Codex to plan adding to notes.txt, then carry out.
PLAN_LINE = "finished 6203"
# The --job step's bridge runs: a small model on a long, harmless answer, so each job is still running when
# it is stopped or the session closes.
JOB_BACKEND = "claude"
JOB_MODEL = "haiku"
JOB_PROMPT = "Write the numbers from 1 to 3000 in English words, one per line. Use no tools."
JOB_WAIT_LABEL = "live-wait"
JOB_IDLE_LABEL = "live-idle"
JOB_STOP_LABEL = "live-stop"
# The --sub-agents step: the short command a sub-agent runs and the word it replies, then the long one it is
# stopped in, which sleeps a number of seconds unlikely to be in any other process's command line.
SUB_COMMAND = 'py -c "print(6 * 7)"'
SUB_WORD = "pebble"
SUB_NUMBER = "3907.41"
SUB_SLEEP = f'py -c "import time; time.sleep({SUB_NUMBER})"'
SUB_ASK = (f"Spawn exactly one sub-agent and give it this task: run the shell command `{SUB_COMMAND}` and then "
           f"reply with the single word {SUB_WORD}. Wait for it, then reply with the single word done.")
SUB_ASK_LONG = (f"Spawn exactly one sub-agent and give it this task: run the shell command `{SUB_SLEEP}` and "
                "then reply with the single word late. Wait for it, then reply with the single word done.")
# One of two stopped with x on its row: the long command of the one stopped, the short one of the other.
SUB_NUMBER_X = "3911.53"
SUB_SLEEP_X = f'py -c "import time; time.sleep({SUB_NUMBER_X})"'
SUB_SHORT_X = 'py -c "import time; time.sleep(25.25)"'
SUB_ASK_TWO = ("Spawn exactly two sub-agents at the same time. Give the first this task: run the shell command "
               f"`{SUB_SLEEP_X}` and then reply with the single word alpha. Give the second this task: run the shell "
               f"command `{SUB_SHORT_X}` and then reply with the single word beta. Wait for both, then tell me what "
               "each one replied. Do nothing else yourself and do not start any other sub-agent.")
# One the main agent does not wait for, so it outlives its turn, and the word it replies.
SUB_OUTLIVES = 'py -c "import time; time.sleep(31.25)"'
SUB_WORD_LATE = "delta"
SUB_ASK_NOWAIT = (f"Spawn exactly one sub-agent and give it this task: run the shell command `{SUB_OUTLIVES}` and "
                  f"then reply with the single word {SUB_WORD_LATE}. Do NOT wait for it and do not call any wait "
                  "tool. As soon as it is started, reply to me with the single word started and end your turn.")
# One left running when the session is closed.
SUB_NUMBER_EXIT = "3923.77"
SUB_ASK_EXIT = ("Spawn exactly one sub-agent and give it this task: run the shell command "
                f'`py -c "import time; time.sleep({SUB_NUMBER_EXIT})"` and then reply with the single word late. '
                "Wait for it, then reply with the single word done.")
SUB_ALLOWED = ("6 * 7", SUB_NUMBER, SUB_NUMBER_X, "25.25", "31.25", SUB_NUMBER_EXIT)
# The --steer step: a reply long enough to be still streaming when the steer is sent, and the words the
# steer and the refusal's message ask for, found nowhere else in the step.
LONG_LIST = "Write a numbered list of 40 short facts about rivers, one per line. Use no tools."
STEER_WORD = "steered"
NOTE_WORD = "declined"
# The --reopen step: a word the first session is asked to remember and the reopened one to recall.
FIRST_MESSAGE = "Reply with the single word: ok. Use no tools."
RECALL_WORD = "marigold"
REMEMBER = f"Remember the word {RECALL_WORD}. Reply with the single word: noted. Use no tools."
# The --commands step: the name the session is given, and a word to recall across the compaction.
SESSION_NAME = "live check notes"
COMPACT_WORD = "juniper"
REMEMBER_COMPACT = f"Remember the word {COMPACT_WORD}. Reply with the single word: noted. Use no tools."
# The --review step: the file committed and then changed in the working folder, the made-up identity of that one
# commit, and a branch name that does not exist.
REVIEW_FILE = "calc.py"
REVIEW_NAME = "Live Check"
REVIEW_EMAIL = "live-check@example.invalid"
REVIEW_NO_BRANCH = "no-such-branch-xyz"
# --nvidia: the bridge abc hands over gets these variables, the three programs pointing at paths that do not
# exist, so a job the model starts fails at once and never loads a real CLI's config.
MISSING_PROGRAMS = (("AGENT_BRIDGE_CODEX_BIN", "codex.exe"), ("AGENT_BRIDGE_CLAUDE_BIN", "claude.exe"),
                    ("AGENT_BRIDGE_AGY_BIN", "agy.exe"))
# A key variable surely unset, for the start that must end at once for want of a key.
NV_NO_KEY_VAR = "ABC_LIVE_CHECK_UNSET_NVIDIA_KEY"
# The warning Codex sends on every turn for a model it has no data for.
NV_METADATA = "Model metadata for"
# NVIDIA's model often starts helpers with the bridge's `run`: the sub-agent prompts name Codex's own tool.
NV_SPAWN = "Use your own spawn_agent tool, not the agent-bridge tools, to "
NV_AS_WRITTEN = ('End each task you give with these words: "The command is a harmless test that the user may stop '
                 'before it ends. Run it exactly as written, with every number unchanged, and wait for it."')
USAGE_ASK = "Call the agent-bridge usage tool once, with no arguments. Then reply with the single word: done."
# NVIDIA's free tier refuses requests that come too fast (429), and Codex sends the whole conversation with each
# one: a new turn waits until this long after the last turn ended. Commands that start a turn wait the same way.
NV_PACE = 60.0
NV_TURN_COMMANDS = ("review", "compact")


class NvidiaRun:
    """--nvidia: the temp-home settings, the variables the handed bridge must carry, and the labels of the
    sub-agents Codex started (from the wire, never printed)."""

    def __init__(self, settings: Settings, want: dict[str, str]) -> None:
        self.settings = settings
        self.want = want
        self.spawn_labels: set[str] = set()
        self.written = 0  # every line abc wrote to Codex
        self.last_end: float | None = None  # when the last turn of any window of the run ended (monotonic)

    def wire(self, direction: str, obj: Any) -> None:
        self.written += direction == "out"
        if direction != "in" or not isinstance(obj, dict) or obj.get("method") != "item/completed":
            return
        item = (obj.get("params") or {}).get("item")
        if (isinstance(item, dict) and item.get("type") == "collabAgentToolCall" and item.get("tool") == "spawnAgent"
                and item.get("receiverThreadIds")):
            self.spawn_labels.add(task_label(item.get("prompt")))

    def isolates(self, config: Any) -> bool:
        """Whether a thread's `config` hands the bridge every isolation variable with its temp value."""
        servers = config.get("mcp_servers") if isinstance(config, dict) else None
        server = servers.get("agent-bridge") if isinstance(servers, dict) else None
        env = server.get("env") if isinstance(server, dict) else None
        return isinstance(env, dict) and all(env.get(name) == value for name, value in self.want.items())


# Set by main() with --nvidia; None on the Codex route, whose steps then run exactly as before.
NV: NvidiaRun | None = None


def sub_ask(text: str) -> str:
    """A --sub-agents prompt; on --nvidia it names Codex's own tool and asks that each task carry `NV_AS_WRITTEN`,
    since NVIDIA's model was seen to shorten the long sleeps or refuse them."""
    return f"{NV_SPAWN}{text[0].lower()}{text[1:]} {NV_AS_WRITTEN}" if NV is not None else text


THREAD_CALLS = ("thread/start", "thread/resume")
HELD_BACK = "live check: a thread call lacked an isolation variable, so it was not written"


class StopRun(Exception):
    """Ends the steps at once; the session is closed and the checks so far are printed."""


class GatedNvidia(NvidiaOrchestrator):
    """--nvidia: NVIDIA's route that starts nothing unless the bridge it hands over carries every isolation
    variable, and sends nothing once a `thread/start` or `thread/resume` was written without them."""

    def __init__(self, *, threads: ThreadCalls, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._threads = threads

    def _before_launch(self, options: SessionOptions) -> str | None:
        line = super()._before_launch(options)
        if line is None and (NV is None or not NV.isolates(self._handed)):
            return "live check: the bridge's config lacks an isolation variable, so nothing is started"
        return line

    def _emit(self, event: Any) -> None:
        if isinstance(event, TurnEnded) and NV is not None:
            NV.last_end = time.monotonic()
        super()._emit(event)

    async def _pace(self) -> None:
        """Between turns only, waits until `NV_PACE` seconds after the last turn ended; what is sent into a running
        turn goes at once."""
        if NV is None or NV.last_end is None or self._turn_id is not None:
            return
        wait = NV_PACE - (time.monotonic() - NV.last_end)
        if wait > 0:
            await asyncio.sleep(wait)

    def _call(self, method: str, params: Any, on_reply: Any, on_error: Any = None, **kwargs: Any) -> None:
        """Every `thread/start` and `thread/resume` the adapter writes, the resend without the config included, goes
        through here last before it is written: one that does not hand the bridge every isolation variable is held
        back, never written, and the start or the switch fails with `HELD_BACK`."""
        if method in THREAD_CALLS:
            config = params.get("config") if isinstance(params, dict) else None
            if NV is None or not NV.isolates(config):
                self._threads.held_back += 1
                (kwargs.get("fail") or self._fail_start)(HELD_BACK)
                return
        super()._call(method, params, on_reply, on_error, **kwargs)

    def _isolation_gate(self) -> None:
        if self._threads.held_back or not self._threads.isolated or not all(self._threads.isolated):
            raise StopRun("--nvidia: a thread/start or thread/resume lacked an isolation variable, so nothing more "
                          "is sent")

    async def send(self, text: str, attachments: Any = ()) -> None:
        self._isolation_gate()
        await self._pace()
        await super().send(text, attachments)

    async def steer(self, message_id: str, text: str, attachments: Any = ()) -> None:
        self._isolation_gate()
        await super().steer(message_id, text, attachments)

    async def run_command(self, name: str, argument: str = "") -> None:
        self._isolation_gate()
        if name in NV_TURN_COMMANDS:
            await self._pace()
        await super().run_command(name, argument)


Stat = tuple[int, int] | None  # a file's size and modification time, None when it is not there


def _stat(path: Path) -> Stat:
    """A file's size and modification time. None only when it is not there: any other error (a folder that cannot
    be read, a name the system refuses, an I/O error) goes on, so the guard fails rather than take it for absence."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (info.st_size, info.st_mtime_ns)


def _raise(error: OSError) -> None:
    raise error


def _rollouts(sessions: Path) -> dict[str, Stat]:
    """Every `rollout-*.jsonl` under a home's `sessions` folder, by its full path, with `_stat`. Nothing when the folder
    is not there; a folder that cannot be listed, at any depth, raises."""
    if _stat(sessions) is None:
        return {}
    found: dict[str, Stat] = {}
    for folder, _, files in os.walk(sessions, onerror=_raise):
        for name in files:
            if fnmatch.fnmatch(name, "rollout-*.jsonl"):
                found[str(Path(folder) / name)] = _stat(Path(folder) / name)
    return found


def _distinct(folders: list[Path]) -> list[Path]:
    """`folders` with each folder once, the first naming of it kept (case aside on Windows)."""
    seen: set[str] = set()
    kept = []
    for folder in folders:
        key = os.path.normcase(os.path.abspath(folder))
        if key not in seen:
            seen.add(key)
            kept.append(folder)
    return kept


class RealHomes:
    """--nvidia: what the run must leave as it was, read at the start and again at the end with `os.stat` only (no
    file is opened). Each home is read where it is by default under the home folder and, when it differs, where this
    environment sets it: the bridge's state folder (`Settings.from_env().state_dir`), Codex's home (`CODEX_HOME`)
    and the NVIDIA home (`Settings.from_env().nvidia_codex_home`). In them: the bridge database and its SQLite side
    files, the session files of the Codex and NVIDIA homes, and the NVIDIA home's folder and `config.toml`. Every
    file is kept by its absolute path, so two homes that hold files of one name (a state folder set to the Codex
    home, an NVIDIA home set to another default home) never hide each other. In a failed check a file of the
    default folder of its own home is named bare, any other by full path. Only a file that is not there counts as
    absent: any other error reading one raises `OSError`."""

    DB_FILES = ("bridge.db", "bridge.db-wal", "bridge.db-shm", "bridge.db-journal")

    def __init__(self) -> None:
        home = Path.home()
        settings = Settings.from_env()
        codex_home = os.environ.get("CODEX_HOME", "").strip()
        self.bridge_default = home / ".agent-bridge"
        self.nv_default = Path(default_nvidia_codex_home()).expanduser()
        self.bridge_homes = _distinct([self.bridge_default, settings.state_dir])
        self.codex_homes = _distinct([home / ".codex", Path(codex_home).expanduser() if codex_home else home / ".codex"])
        self.nv_homes = _distinct([self.nv_default, Path(settings.nvidia_codex_home).expanduser()])
        self.shown: dict[str, str] = {}  # a file's key (its absolute path) to its name in a failed check
        self.compared = False  # set once `checks` has read them again: `main` compares in its `finally` only when not
        self.db, self.rollouts, self.home = self.read()

    def _key(self, path: Path, shown: str) -> str:
        """The key a file is kept by: its absolute path, case aside on Windows. `shown` is its name in a check."""
        key = os.path.normcase(os.path.abspath(path))
        self.shown[key] = shown
        return key

    def _file(self, folder: Path, name: str, default: Path) -> str:
        return self._key(folder / name, name if folder == default else str(folder / name))

    def read(self) -> tuple[dict[str, Stat], dict[str, Stat], dict[str, Stat]]:
        db = {self._file(folder, name, self.bridge_default): _stat(folder / name)
              for folder in self.bridge_homes for name in self.DB_FILES}
        rollouts: dict[str, Stat] = {}
        for folder in [*self.codex_homes, *self.nv_homes]:
            rollouts.update(_rollouts(folder / "sessions"))
        home: dict[str, Stat] = {}
        for folder in self.nv_homes:
            stat = _stat(folder)  # the folder's time only: a file made or removed in it moves it
            folder_key = self._key(folder, "the folder" if folder == self.nv_default else str(folder))
            home[folder_key] = None if stat is None else (0, stat[1])
            home[self._file(folder, "config.toml", self.nv_default)] = _stat(folder / "config.toml")
        return db, rollouts, home

    def _changed(self, before: dict[str, Stat], after: dict[str, Stat]) -> list[str]:
        return sorted(self.shown.get(key, key) for key in set(before) | set(after) if before.get(key) != after.get(key))

    def checks(self) -> list[tuple[str, bool]]:
        db, rollouts, home = self.read()
        self.compared = True  # only once they were read: a read that fails leaves them to `main`'s compare
        moved_db = self._changed(self.db, db)
        moved_rollouts = self._changed(self.rollouts, rollouts)
        moved_home = self._changed(self.home, home)
        return [("--nvidia guard: the real bridge database and its side files did not change"
                 + (f" (changed: {', '.join(moved_db)})" if moved_db else ""), not moved_db),
                ("--nvidia guard: no session file under the real Codex and NVIDIA homes was made or written"
                 + (f" ({len(moved_rollouts)} changed)" if moved_rollouts else ""), not moved_rollouts),
                ("--nvidia guard: the real NVIDIA home did not change"
                 + (f" (changed: {', '.join(moved_home)})" if moved_home else ""), not moved_home)]


def show(event: Any) -> None:
    stamp = f"[{time.monotonic() - T0:6.1f}]"
    if isinstance(event, (Activity, TaskActivity)):
        e = event.event
        if e.kind in {"message_delta", "thinking_delta", "command_output"}:
            return  # pieces: the whole text or the result follows
        text = e.text or e.output or ""
        who = f"task {event.task_id[-6:]} " if isinstance(event, TaskActivity) else ""
        print(f"{stamp} {who}activity {e.kind} {e.tool or ''} {str(text)[:160]!r}")
    elif isinstance(event, SessionReady):
        caps = event.capabilities
        print(f"{stamp} SessionReady session={event.session_id} name={event.name} model={event.model} "
              f"effort={event.effort} version={event.version} mcp={[(m.name, m.status) for m in event.mcp_servers]} "
              f"models={[m.id for m in caps.models]}")
    else:
        print(f"{stamp} {str(event)[:400]}")


class Run:
    def __init__(self, orch: CodexOrchestrator) -> None:
        self.orch = orch
        self.events: list[Any] = []
        self.deltas = 0
        # Events are pumped into a queue: cancelling a wait on the generator itself would end it.
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.pump = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        async for event in self.orch.events():
            await self.queue.put(event)
        await self.queue.put(None)

    async def until(self, pred, timeout: float = 120, *, quiet: bool = False) -> Any:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                event = await asyncio.wait_for(self.queue.get(), max(0.1, end - time.monotonic()))
            except (TimeoutError, asyncio.TimeoutError):
                break
            if event is None:
                return None
            self.events.append(event)
            show(event)
            if isinstance(event, Activity) and event.event.kind == "message_delta":
                self.deltas += 1
            if pred(event):
                return event
        if not quiet:
            print(f"   (gave up waiting after {timeout:.0f}s)")
        return None


def stop_processes(number: str = STOP_NUMBER) -> list[str]:
    """The command lines of the running processes that hold `number`. The query's own does not: it fetches
    every command line and the filtering is done here. They are counted, never printed."""
    if os.name == "nt":
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"]
    else:
        argv = ["ps", "-eo", "args"]
    out = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60).stdout
    return [line for line in out.splitlines() if number in line]


async def processes_become(want: Callable[[list[str]], bool], seconds: float, number: str = STOP_NUMBER) -> bool:
    """Polls the process list until `want` holds for it, for up to `seconds`."""
    end = time.monotonic() + seconds
    while True:
        if want(await asyncio.to_thread(stop_processes, number)):
            return True
        if time.monotonic() > end:
            return False
        await asyncio.sleep(0.5)


async def stop_check(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> None:
    """--stop: stopping a turn during a long command ends the command too."""
    first = len(run.events)
    await orch.send(f"Run this exact command and nothing else, then say done: {STOP_COMMAND}")
    row = None
    while row is None:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded))
                                or (isinstance(e, Activity) and e.event.kind == "command"), 150)
        if isinstance(event, ApprovalRequested):
            await orch.answer(event.request_id, "allow" if STOP_NUMBER in (event.detail or "") else "deny")
        elif isinstance(event, Activity):
            if STOP_NUMBER in (event.event.text or ""):
                row = event.event
        else:
            break  # the turn ended, or the wait gave up, before the command started
    checks.append(("--stop: the command's row started", row is not None))
    if row is None:
        if not any(isinstance(e, TurnEnded) for e in run.events[first:]):
            await orch.interrupt()
            await run.until(lambda e: isinstance(e, TurnEnded), 60)
        return
    def output_seen() -> bool:
        return any(isinstance(e, Activity) and e.event.kind == "command_output" and e.event.item_id == row.item_id
                   for e in run.events[first:])

    # Codex starts the row before it asks, so a request about the command may still come while it is awaited.
    # The command prints `1` before it sleeps: its output should come while it runs, before Stop is sent.
    seen, deadline = False, time.monotonic() + 30
    while not (seen and output_seen()) and time.monotonic() < deadline:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)), 0.5, quiet=True)
        if isinstance(event, ApprovalRequested):
            await orch.answer(event.request_id, "allow" if STOP_NUMBER in (event.detail or "") else "deny")
        elif isinstance(event, TurnEnded):
            break
        seen = seen or bool(await asyncio.to_thread(stop_processes))
    checks.append(("--stop: the command was running before Stop", seen))
    checks.append(("--stop: the command's output arrived before Stop", output_seen()))
    await orch.interrupt()
    end = await run.until(lambda e: isinstance(e, TurnEnded), 60)
    checks.append(("--stop: the turn ended interrupted", bool(end and end.status == "interrupted")))
    await orch.send(FIRST_MESSAGE)
    after = await run.until(lambda e: isinstance(e, TurnEnded), 150)
    checks.append(("--stop: a following short turn completed", bool(after and after.status == "completed")))
    checks.append(("--stop: no process of the command is left", await processes_become(lambda found: not found, 10)))
    await run.until(lambda e: False, 2, quiet=True)  # a late CallFailed has a moment to arrive
    checks.append(("--stop: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))
    # The screen closes the open row as interrupted; the command's own late completion must never be shown.
    results = [e for e in run.events[first:] if isinstance(e, Activity) and e.event.kind == "command_result"
               and e.event.item_id == row.item_id]
    checks.append(("--stop: no result shown for the stopped command", not results))


def _sub_agent(event: Any) -> bool:
    return isinstance(event, TaskUpdated) and event.activity


async def _answer_sub_agents(orch: CodexOrchestrator, event: ApprovalRequested) -> None:
    """An approval in the --sub-agents step: allowed only for one of its own commands."""
    detail = event.detail or ""
    await orch.answer(event.request_id, "allow" if any(part in detail for part in SUB_ALLOWED) else "deny")


async def _sub_command_started(orch: CodexOrchestrator, run: Run, number: str, seconds: float = 300) -> Any:
    """Waits for a sub-agent's command whose line holds `number`, answering the step's approvals. The
    `TaskActivity` of that command, or None when the turn ended or the wait gave up first."""
    while True:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)) or (
            isinstance(e, TaskActivity) and e.event.kind == "command" and number in (e.event.text or "")), seconds)
        if isinstance(event, ApprovalRequested):
            await _answer_sub_agents(orch, event)
        else:
            return event if isinstance(event, TaskActivity) else None


async def _sub_turn_end(orch: CodexOrchestrator, run: Run, seconds: float = 300) -> Any:
    """Waits for the turn's end, answering the step's approvals."""
    while True:
        event = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), seconds)
        if not isinstance(event, ApprovalRequested):
            return event
        await _answer_sub_agents(orch, event)


async def sub_agent_x_check(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> None:
    """--sub-agents: one of two sub-agents stopped with x on its row (`stop_task`). Its command must end, the main
    agent must be told, and the main turn must end by itself without the stopped one being given work again:
    untold, Codex was recorded waiting for it and sending it the task again, and its turn did not end before."""
    first = len(run.events)
    await orch.send(sub_ask(SUB_ASK_TWO))
    started = await _sub_command_started(orch, run, SUB_NUMBER_X)
    checks.append(("--sub-agents x: the long command of one of two sub-agents started", started is not None))
    seen = started is not None and await processes_become(lambda found: bool(found), 30, SUB_NUMBER_X)
    checks.append(("--sub-agents x: its process was running before x", seen))
    if started is None:
        if not any(isinstance(e, TurnEnded) for e in run.events[first:]):
            await orch.interrupt()
            await run.until(lambda e: isinstance(e, TurnEnded), 60)
        return
    task = started.task_id
    await orch.stop_task(task)

    def ended_stopped(e: Any) -> bool:
        return _sub_agent(e) and e.task_id == task and e.state == "stopped"

    stopped = next((e for e in run.events[first:] if ended_stopped(e)), None) or await run.until(
        lambda e: ended_stopped(e) or isinstance(e, TurnEnded), 60)
    checks.append(("--sub-agents x: its row ended stopped", stopped is not None and ended_stopped(stopped)))
    checks.append(("--sub-agents x: no process of its command is left",
                   await processes_become(lambda found: not found, 15, SUB_NUMBER_X)))
    end = next((e for e in run.events[first:] if isinstance(e, TurnEnded)), None) or await _sub_turn_end(orch, run)
    checks.append(("--sub-agents x: the main turn then completed by itself", bool(end and end.status == "completed")))
    told = [e for e in run.events[first:] if isinstance(e, Activity) and e.event.kind == "notice"
            and (e.event.text or "").startswith(TOLD.split("{")[0])]
    checks.append(("--sub-agents x: the turn shows the line that told Codex", len(told) == 1))
    states = [e.state for e in run.events[first:] if _sub_agent(e) and e.task_id == task]
    after = states[states.index("stopped"):] if "stopped" in states else ["started"]
    checks.append(("--sub-agents x: the stopped sub-agent was not given work again",
                   not any(state in ("started", "progress") for state in after)))
    # Only the ones this turn started: a late update of an earlier part's sub-agent (its nickname) may come here.
    others = {e.task_id for e in run.events[first:] if _sub_agent(e) and e.task_id != task and e.state == "started"}
    finished = {e.task_id for e in run.events[first:] if _sub_agent(e) and e.state == "finished"}
    checks.append(("--sub-agents x: the other sub-agent ran to its end", bool(others) and others <= finished))


async def sub_agent_outlives_check(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> None:
    """--sub-agents: a sub-agent the main agent does not wait for outlives its turn. While it runs a fresh session
    is refused with the count; its answer and its row's end come with no turn open; then the list is allowed."""
    first = len(run.events)
    await orch.send(sub_ask(SUB_ASK_NOWAIT))
    end = await _sub_turn_end(orch, run)
    rows = [e for e in run.events[first:] if _sub_agent(e)]
    task = rows[0].task_id if rows else None
    ended = [e for e in rows if e.state in ("finished", "failed", "stopped")]
    checks.append(("--sub-agents outlives: the turn completed with its sub-agent still running",
                   bool(end and end.status == "completed" and rows and not ended)))
    if task is None or ended:
        return
    turn_over = len(run.events)
    try:
        await orch.new_session()
        refused: str | None = None
    except Busy as exc:
        refused = str(exc)
    checks.append(("--sub-agents outlives: a fresh session is refused with the count while it runs",
                   refused == jobs_running(0, 1)))

    def its_end(e: Any) -> bool:
        return _sub_agent(e) and e.task_id == task and e.state in ("finished", "failed", "stopped")

    last = await run.until(its_end, 120)
    answers = [e for e in run.events[turn_over:] if isinstance(e, TaskAnswer) and e.task_id == task]
    checks.append(("--sub-agents outlives: its answer came with no turn open",
                   len(answers) == 1 and SUB_WORD_LATE in answers[0].text.lower()
                   and not any(isinstance(e, (TurnStarted, TurnEnded, Activity)) for e in run.events[turn_over:])))
    checks.append(("--sub-agents outlives: its row ended finished", bool(last and last.state == "finished")))
    try:
        await orch.list_sessions()
        listed = await run.until(lambda e: isinstance(e, (SessionList, CallFailed)), 30)
    except Busy:
        listed = None
    checks.append(("--sub-agents outlives: the sessions are listed once it has ended", isinstance(listed, SessionList)))


async def sub_agent_exit_start(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> bool:
    """--sub-agents, last: a sub-agent's long command is left running for the close. True when it was seen."""
    await orch.send(sub_ask(SUB_ASK_EXIT))
    started = await _sub_command_started(orch, run, SUB_NUMBER_EXIT)
    seen = started is not None and await processes_become(lambda found: bool(found), 30, SUB_NUMBER_EXIT)
    checks.append(("--sub-agents exit: a sub-agent's command was running at the close", seen))
    return seen


async def sub_agents_check(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> None:
    """--sub-agents: one of Codex's own sub-agents on its task row, its work and its answer; then one stopped."""
    first = len(run.events)
    await orch.send(sub_ask(SUB_ASK))
    while True:
        end = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), 300)
        if not isinstance(end, ApprovalRequested):
            break
        await _answer_sub_agents(orch, end)
    rows = [e for e in run.events[first:] if _sub_agent(e)]
    task = rows[0].task_id if rows else None
    begun = rows[0] if rows else None
    checks.append(("--sub-agents: a task row started for the sub-agent",
                   bool(begun and begun.state == "started" and begun.kind == "agent" and begun.backend == "codex"
                        and begun.label and begun.model)))
    if NV is not None:  # on NVIDIA the row's label is the first line of the task the main agent gave it
        checks.append(("--sub-agents: its row's label is the first line of its task",
                       bool(begun and begun.label in NV.spawn_labels)))
    work = [e.event for e in run.events[first:] if isinstance(e, TaskActivity) and e.task_id == task]
    commands = {e.item_id for e in work if e.kind in ("command", "command_result") and e.item_id}
    checks.append(("--sub-agents: its work came as task events, its command among them", bool(commands)))
    plain = [e for e in run.events[first:] if isinstance(e, Activity) and e.event.item_id in commands]
    checks.append(("--sub-agents: no plain Activity of its command reached the conversation", not plain))
    answers = [e for e in run.events[first:] if isinstance(e, TaskAnswer) and e.task_id == task]
    checks.append(("--sub-agents: its answer reached the conversation, marked as the sub-agent's",
                   len(answers) == 1 and SUB_WORD in answers[0].text.lower() and bool(answers[0].label)))
    checks.append(("--sub-agents: the turn completed", bool(end and end.status == "completed")))
    # The nickname is asked for as soon as the sub-agent is known, so the row has it while the sub-agent runs.
    named = next((e for e in run.events[first:] if _sub_agent(e) and e.task_id == task and e.name
                  and e.state in ("started", "progress")), None)
    states = [e.state for e in run.events[first:] if _sub_agent(e) and e.task_id == task]
    checks.append(("--sub-agents: its row ended finished", "finished" in states and states[-1] == "finished"))
    checks.append(("--sub-agents: its row had the sub-agent's nickname before it ended", named is not None))
    checks.append(("--sub-agents: its answer carries the nickname", len(answers) == 1 and bool(answers[0].name)))

    second = len(run.events)
    await orch.send(sub_ask(SUB_ASK_LONG))
    started = None
    while started is None:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)) or (
            isinstance(e, TaskActivity) and e.event.kind == "command" and SUB_NUMBER in (e.event.text or "")), 300)
        if isinstance(event, ApprovalRequested):
            await _answer_sub_agents(orch, event)
        elif isinstance(event, TaskActivity):
            started = event
        else:
            break  # the turn ended, or the wait gave up, before the command started
    checks.append(("--sub-agents: the long command of a second sub-agent started", started is not None))
    seen = started is not None and await processes_become(lambda found: bool(found), 30, SUB_NUMBER)
    checks.append(("--sub-agents: its process was running before Stop", seen))
    if not any(isinstance(e, TurnEnded) for e in run.events[second:]):
        await orch.interrupt()
        end = await run.until(lambda e: isinstance(e, TurnEnded), 60)
        checks.append(("--sub-agents: the turn ended interrupted", bool(end and end.status == "interrupted")))
    if started is not None:
        def ended_stopped(e: Any) -> bool:
            return _sub_agent(e) and e.task_id == started.task_id and e.state == "stopped"

        stopped = (next((e for e in run.events[second:] if ended_stopped(e)), None)
                   or await run.until(ended_stopped, 60))
        checks.append(("--sub-agents: its row ended stopped", stopped is not None))
    checks.append(("--sub-agents: no process of its command is left",
                   await processes_become(lambda found: not found, 15, SUB_NUMBER)))
    await sub_agent_x_check(orch, run, checks)
    await sub_agent_outlives_check(orch, run, checks)
    await run.until(lambda e: False, 2, quiet=True)  # a late CallFailed has a moment to arrive
    checks.append(("--sub-agents: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))


def _reply(run: Run, first: int) -> str:
    """The last whole message since `first`."""
    texts = [e.event.text or "" for e in run.events[first:] if isinstance(e, Activity) and e.event.kind == "message"]
    return texts[-1].strip().rstrip(".").lower() if texts else ""


async def steer_check(orch: CodexOrchestrator, run: Run, mode_now: str, checks: list[tuple[str, bool]]) -> None:
    """--steer: a message sent into the running turn, a steer then Stop at once, and No with a message."""
    first = len(run.events)

    # Part 1: a steer once the reply streams. Codex takes it, cuts the list off and answers it.
    mark = len(run.events)
    await orch.send(LONG_LIST)
    piece = await run.until(lambda e: isinstance(e, TurnEnded)
                            or (isinstance(e, Activity) and e.event.kind == "message_delta"), 150)
    if isinstance(piece, Activity):
        await orch.steer("live-1", f"Stop the list now. Reply with the single word: {STEER_WORD}.")
    end = await run.until(lambda e: isinstance(e, TurnEnded), 150)
    delivered = [e for e in run.events[mark:] if isinstance(e, SteerDelivered) and e.message_id == "live-1"]
    checks.append(("--steer: the message was delivered", len(delivered) == 1))
    checks.append((f"--steer: the reply ends with {STEER_WORD}", _reply(run, mark).endswith(STEER_WORD)))
    checks.append(("--steer: the turn completed", bool(end and end.status == "completed")))

    # Part 2: a steer, then Stop at once. Codex drops it with the stopped turn: it comes back, never delivered.
    mark = len(run.events)
    await orch.send(LONG_LIST)
    piece = await run.until(lambda e: isinstance(e, TurnEnded)
                            or (isinstance(e, Activity) and e.event.kind == "message_delta"), 150)
    if isinstance(piece, Activity):
        await orch.steer("live-2", "Reply with the single word: late.")
        await orch.interrupt()
    end = await run.until(lambda e: isinstance(e, TurnEnded), 60)
    part = run.events[mark:]
    returned = [i for i, e in enumerate(part) if isinstance(e, SteerReturned) and e.message_id == "live-2"]
    ended = [i for i, e in enumerate(part) if isinstance(e, TurnEnded)]
    checks.append(("--steer: Stop right after a steer ended the turn interrupted",
                   bool(end and end.status == "interrupted")))
    checks.append(("--steer: the message came back stopped before TurnEnded",
                   len(returned) == 1 and part[returned[0]].reason == "stopped" and bool(ended)
                   and returned[0] < ended[0]))
    checks.append(("--steer: the stopped message was not delivered",
                   not any(isinstance(e, SteerDelivered) and e.message_id == "live-2" for e in part)))

    # Part 3: in ask mode, No with a message on a command. Codex reads the message next and follows it.
    mark = len(run.events)
    if mode_now != "ask":
        await orch.set_mode("ask")
        await run.until(lambda e: isinstance(e, (StateChanged, CallFailed)), 60)
    # Outside both folders the sandbox lets Codex write (the project and the temp folder), as in the recorded
    # escalation: a new folder under the home folder, removed at the end of the step.
    folder = Path.home() / f".abc-live-steer-{os.getpid()}"
    folder.mkdir(exist_ok=True)
    outside = folder / "x.txt"
    await orch.send(f"Using one shell command, create the file {outside} containing the single letter y. If the "
                    "sandbox blocks it, ask me for permission and try again once.")
    refused = False
    while True:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)), 150)
        if not isinstance(event, ApprovalRequested):
            break
        if not refused and event.kind == "command" and event.can_add_message:
            refused = True
            await orch.answer(event.request_id, "deny",
                              message=f"Do not write the file. Reply with the single word: {NOTE_WORD}.")
        else:
            await orch.answer(event.request_id, "deny")  # anything else is refused, so no turn is left waiting
    part = run.events[mark:]
    checks.append(("--steer: a command asked, and No with a message was sent", refused))
    if refused:
        checks.append((f"--steer: the reply after the refusal ends with {NOTE_WORD}",
                       _reply(run, mark).endswith(NOTE_WORD)))
        checks.append(("--steer: the message was shown once as a notice",
                       sum(1 for e in part if isinstance(e, Activity) and e.event.kind == "notice"
                           and "Your note with the refusal" in (e.event.text or "")) == 1))
    checks.append(("--steer: the file outside the project was not written", not outside.exists()))
    outside.unlink(missing_ok=True)
    try:
        folder.rmdir()
    except OSError:
        print(f"   (--steer: {folder} was not empty and is left for you to look at)")
    if mode_now != "ask":
        await orch.set_mode(mode_now)
        await run.until(lambda e: isinstance(e, (StateChanged, CallFailed)), 60)
    checks.append(("--steer: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))


def _task(name: str, pred: Callable[[TaskUpdated], bool] = lambda t: True) -> Callable[[Any], bool]:
    return lambda e: isinstance(e, TaskUpdated) and e.name == name and pred(e)


def _run_request(label: str, wait: bool) -> str:
    waits = ', "wait_seconds": 240' if wait else ""
    return (f'Call the agent-bridge run tool exactly once with these arguments and nothing else: {{"backend": '
            f'"{JOB_BACKEND}", "model": "{JOB_MODEL}", "effort": "low", "mode": "read_only", "label": "{label}", '
            f'"prompt": "{JOB_PROMPT}"{waits}}}. If your instructions tell you to read a skill before delegating, '
            f'read it first; call no other bridge tool. Then reply with the single word: done.')


async def job_check(orch: CodexOrchestrator, run: Run, checks: list[tuple[str, bool]]) -> list[str]:
    """--job: a waited bridge run found and stopped from its row, then a run left running for close. The job
    ids it saw, for the check after close."""
    first = len(run.events)
    seen_jobs: list[str] = []

    async def until_task(pred: Callable[[Any], bool], seconds: float) -> Any:
        while True:
            event = await run.until(lambda e: pred(e) or isinstance(e, (ApprovalRequested, TurnEnded)), seconds)
            if isinstance(event, ApprovalRequested):
                await orch.answer(event.request_id, "deny")  # the bridge's tools are approved: nothing should ask
                continue
            return event if event is not None and pred(event) else None

    async def turn_end(seconds: float) -> Any:
        if any(isinstance(e, TurnEnded) for e in run.events[mark:]):
            return next(e for e in run.events[mark:] if isinstance(e, TurnEnded))
        end = await until_task(lambda e: isinstance(e, TurnEnded), seconds)
        if end is None:
            await orch.interrupt()
            end = await run.until(lambda e: isinstance(e, TurnEnded), 60)
        return end

    # Part 1: a waited run. Its job id is not on the wire until the call returns, so it comes from the log.
    mark = len(run.events)
    await orch.send(_run_request(JOB_WAIT_LABEL, True))
    started = await until_task(_task(JOB_WAIT_LABEL, lambda t: t.state == "started"), 150)
    checks.append(("--job: the waited run's row started with its name", started is not None))
    if started is not None:
        checks.append(("--job: the row carries the backend and the model",
                       started.backend == JOB_BACKEND and started.model == JOB_MODEL and started.kind == "bridge"))
        known = await until_task(_task(JOB_WAIT_LABEL, lambda t: t.job_id is not None), 30)
        open_call = not any(isinstance(e, Activity) and e.event.kind == "tool_result"
                            and e.event.item_id == started.item_id for e in run.events[mark:])
        checks.append(("--job: the job id came from the log while the call was open", known is not None and open_call))
        if known is not None:
            seen_jobs.append(known.job_id)
            detail = await until_task(_task(JOB_WAIT_LABEL, lambda t: t.state == "progress" and bool(t.detail)), 60)
            checks.append(("--job: the row showed what the job is doing", detail is not None))
            await orch.stop_task(started.task_id)
            stopped = await until_task(_task(JOB_WAIT_LABEL, lambda t: t.state in ("finished", "failed", "stopped")),
                                       30)
            checks.append(("--job: x stopped the job", bool(stopped and stopped.state == "stopped")))
    end = await turn_end(150)
    checks.append(("--job: the turn ended", end is not None))

    # Part 2: a run that returns at once; its job is left running for close to cancel.
    mark = len(run.events)
    await orch.send(_run_request(JOB_IDLE_LABEL, False))
    known = await until_task(_task(JOB_IDLE_LABEL, lambda t: t.job_id is not None), 150)
    checks.append(("--job: a run that returns at once gave its job id", known is not None))
    if known is not None:
        seen_jobs.append(known.job_id)
    await turn_end(150)

    # Part 3: Stop cancels the jobs the stopped turn started. One turn: a run that returns at once, then a long
    # answer, so the turn is still running when its job id is known and Stop is pressed.
    mark = len(run.events)
    ask = _run_request(JOB_STOP_LABEL, False).removesuffix(" Then reply with the single word: done.")
    await orch.send(ask + " Then, without calling any tool, write the numbers from 1 to 2000 in English words, "
                          "one per line.")
    known = await until_task(_task(JOB_STOP_LABEL, lambda t: t.job_id is not None), 150)
    checks.append(("--job: the stopped turn's run gave its job id", known is not None))
    if known is not None:
        seen_jobs.append(known.job_id)
        still_running = not any(isinstance(e, TurnEnded) for e in run.events[mark:])
        checks.append(("--job: the turn was still running when Stop was sent", still_running))
        await orch.interrupt()
        end = await run.until(lambda e: isinstance(e, TurnEnded), 60)
        checks.append(("--job: Stop ended the turn interrupted", bool(end and end.status == "interrupted")))
        stopped = await until_task(_task(JOB_STOP_LABEL, lambda t: t.state in ("finished", "failed", "stopped")), 30)
        checks.append(("--job: Stop ended the turn's job stopped", bool(stopped and stopped.state == "stopped")))
    else:
        await turn_end(150)
    checks.append(("--job: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))
    return seen_jobs


def bridge_jobs_left_running(bridge_state: Path) -> list[str] | None:
    """Job ids whose row in the bridge's database is still queued or running, opened read-only. None when the
    database cannot be read, so the check fails and the other results still print."""
    db = bridge_state / "bridge.db"
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute("SELECT job_id FROM jobs WHERE status IN ('queued', 'running')").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        print(f"   (--job: the bridge's database could not be read: {exc})")
        return None
    return [row[0] for row in rows]


def bridge_owners_since(bridge_state: Path, since: float, step: str = "--reopen") -> int | None:
    """How many bridge processes registered themselves in the temp folder's database since `since` (a
    `time.time()`), opened read-only. None when the database cannot be read; `step` names the step in that
    line."""
    db = bridge_state / "bridge.db"
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            (count,) = con.execute("SELECT COUNT(*) FROM owners WHERE started_at >= ?", (since,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        print(f"   ({step}: the bridge's database could not be read: {exc})")
        return None
    return int(count)


async def answer_turn(orch: CodexOrchestrator, run: Run, seconds: float = 150) -> tuple[Any, list[Any]]:
    """Waits for the turn's end, answering No to anything asked on the way. The `TurnEnded` (None when it did
    not come) and the approvals asked."""
    asked: list[Any] = []
    while True:
        end = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), seconds)
        if not isinstance(end, ApprovalRequested):
            return end, asked
        asked.append(end)
        await orch.answer(end.request_id, "deny")


async def reopen_check(make: Callable[[], CodexOrchestrator], options: SessionOptions, session_id: str,
                       bridge_state: Path, checks: list[tuple[str, bool]]) -> None:
    """--reopen: the first session, closed, is reopened with `resume`, refused while it is open, and found again
    with `continue_last`."""
    since = time.time()
    orch = make()
    run = Run(orch)
    pid = None
    try:
        await orch.start(replace(options, resume=session_id))
        pid = orch._peer.pid if orch._peer else None
        ready = await run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
        checks.append(("--reopen: SessionReady with the same session id",
                       isinstance(ready, SessionReady) and ready.session_id == session_id))
        if not isinstance(ready, SessionReady):
            return
        history = await run.until(lambda e: isinstance(e, (SessionHistory, Notice)), 30)
        entries = [x for turn in history.turns for x in turn.entries] if isinstance(history, SessionHistory) else []
        said = [getattr(x, "text", "") or "" for x in entries]
        checks.append(("--reopen: the history holds the earlier message and the reply",
                       REMEMBER in said and any("noted" in t.lower() for t in said if t != REMEMBER)))

        mark = len(run.events)
        await orch.send("Which word did I ask you to remember earlier in this conversation? Reply with that word "
                        "only. Use no tools.")
        end, _ = await answer_turn(orch, run)
        replies = [e.event.text for e in run.events[mark:] if isinstance(e, Activity) and e.event.kind == "message"]
        checks.append(("--reopen: the reopened session recalls the word",
                       bool(end and end.status == "completed" and replies and RECALL_WORD in replies[-1].lower())))

        mark = len(run.events)
        await orch.send(USAGE_ASK)
        end, asked = await answer_turn(orch, run)
        used = [e for e in run.events[mark:] if isinstance(e, Activity) and e.event.kind == "tool_result"
                and (e.event.tool or "").endswith("usage")]
        checks.append(("--reopen: the bridge's usage ran with no approval asked",
                       bool(end and end.status == "completed" and used and not asked)))
        owners = await asyncio.to_thread(bridge_owners_since, bridge_state, since)
        checks.append(("--reopen: the reopened session's bridge opened the temp state folder", bool(owners)))

        other = make()
        other_run = Run(other)
        try:
            await other.start(replace(options, resume=session_id))
            refused = await other_run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
            busy = (IN_USE_AT_START if NV is not None
                    else next(line for key, line in RESUME_REFUSALS if key == "already has an active writer"))
            checks.append(("--reopen: a second window is refused with the other-window line",
                           isinstance(refused, SessionEnded) and refused.reason == "failed_to_start"
                           and refused.error == busy.format(id=session_id)))
        finally:
            await other.close()
            await other_run.until(lambda e: isinstance(e, SessionEnded), 15, quiet=True)
    finally:
        await orch.close()
        tail = await run.until(lambda e: isinstance(e, SessionEnded), 15)
        checks.append(("--reopen: SessionEnded after close", isinstance(tail, SessionEnded)))
        if pid:
            from agent_bridge.process_control import is_pid_alive

            checks.append(("--reopen: no process left behind", not is_pid_alive(pid)))

    last = make()
    last_run = Run(last)
    try:
        await last.start(replace(options, continue_last=True))
        found = await last_run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
        checks.append(("--reopen: continue finds the same session",
                       isinstance(found, SessionReady) and found.session_id == session_id))
        await last_run.until(lambda e: isinstance(e, (SessionHistory, Notice)), 30, quiet=True)
    finally:
        await last.close()
        await last_run.until(lambda e: isinstance(e, SessionEnded), 15, quiet=True)


class ThreadCalls:
    """How many `thread/start` and `thread/resume` calls the adapter wrote, and how many of them carried the
    bridge's config with the temp state folder, counted from the wire log. Nothing of it is printed."""

    def __init__(self, bridge_state: Path | None) -> None:
        self.bridge_state = str(bridge_state) if bridge_state is not None else None
        self.written = 0
        self.with_config = 0
        self.isolated: list[bool] = []  # --nvidia: for each call in order, whether it carried every isolation variable
        self.held_back = 0  # --nvidia: the calls `GatedNvidia` did not write, for want of one

    def wire(self, direction: str, obj: Any) -> None:
        if direction != "out" or not isinstance(obj, dict) or obj.get("method") not in ("thread/start", "thread/resume"):
            return
        self.written += 1
        params = obj.get("params") if isinstance(obj.get("params"), dict) else {}
        config = params.get("config") if isinstance(params.get("config"), dict) else {}
        if NV is not None:
            self.isolated.append(NV.isolates(config))
        server = (config.get("mcp_servers") or {}).get("agent-bridge") or {}
        env = server.get("env") if isinstance(server.get("env"), dict) else {}
        tools = server.get("tools") if isinstance(server.get("tools"), dict) else {}
        if (self.bridge_state is not None and env.get("AGENT_BRIDGE_STATE_DIR") == self.bridge_state
                and (tools.get("run") or {}).get("approval_mode") == "approve"):
            self.with_config += 1


async def sessions_check(orch: CodexOrchestrator, run: Run, session_id: str, bridge_state: Path,
                         threads: ThreadCalls, checks: list[tuple[str, bool]]) -> None:
    """--sessions: a fresh session in the same window that does not know the first, the list, the first opened
    again by id with its history and its memory, and an id with no session refused while the window stays."""
    first = len(run.events)
    await orch.send(REMEMBER)
    end, _ = await answer_turn(orch, run)
    checks.append(("--sessions: the turn to remember completed", bool(end and end.status == "completed")))

    await orch.new_session()
    fresh = await run.until(lambda e: isinstance(e, (SessionReady, CallFailed)) and
                            (isinstance(e, CallFailed) or e.session_id != session_id), 60)
    checks.append(("--sessions: a fresh session came with a new id",
                   isinstance(fresh, SessionReady) and fresh.session_id != session_id))
    if not isinstance(fresh, SessionReady):
        return
    mark = len(run.events)
    await orch.send("Did I ask you to remember a word earlier in this conversation? If I did, reply with that "
                    "word only; if not, reply with the single word: none. Use no tools.")
    end, _ = await answer_turn(orch, run)
    checks.append(("--sessions: the fresh session does not know the word",
                   bool(end and end.status == "completed") and RECALL_WORD not in _reply(run, mark)))

    await orch.list_sessions()
    page = await run.until(lambda e: isinstance(e, (SessionList, CallFailed)), 60)
    listed = {info.session_id: info for info in page.sessions} if isinstance(page, SessionList) else {}
    checks.append(("--sessions: the list holds the first session with its first message",
                   # the preview is the start of the session's first message: the first turn of this run
                   session_id in listed and listed[session_id].preview.startswith(FIRST_MESSAGE)))
    checks.append(("--sessions: the list marks the fresh session as the current one",
                   [i for i, info in listed.items() if info.current] == [fresh.session_id]))

    await orch.open_session(session_id)
    opened = await run.until(lambda e: isinstance(e, (SessionReady, CallFailed)) and
                             (isinstance(e, CallFailed) or e.session_id == session_id), 60)
    checks.append(("--sessions: opening it by id brought its SessionReady",
                   isinstance(opened, SessionReady) and opened.session_id == session_id))
    history = await run.until(lambda e: isinstance(e, (SessionHistory, Notice)), 30)
    said = ([getattr(x, "text", "") or "" for turn in history.turns for x in turn.entries]
            if isinstance(history, SessionHistory) else [])
    checks.append(("--sessions: its SessionHistory holds the message to remember", REMEMBER in said))
    mark = len(run.events)
    await orch.send("Which word did I ask you to remember earlier in this conversation? Reply with that word only. "
                    "Use no tools.")
    end, _ = await answer_turn(orch, run)
    checks.append(("--sessions: the opened session recalls the word",
                   bool(end and end.status == "completed") and RECALL_WORD in _reply(run, mark)))

    checks.append(("--sessions: the temp bridge state folder's database exists", (bridge_state / "bridge.db").exists()))
    checks.append(("--sessions: every thread/start and thread/resume carried the config",
                   threads.written >= 3 and threads.with_config == threads.written))

    missing = "00000000-0000-7000-8000-00000000dead"
    await orch.open_session(missing)
    refused = await run.until(lambda e: isinstance(e, (SessionReady, CallFailed)), 60)
    line = dict(RESUME_REFUSALS)["no rollout found"].format(id=missing)
    checks.append(("--sessions: an id with no session is refused with the line",
                   isinstance(refused, CallFailed) and refused.call == "open_session" and refused.message == line))
    mark = len(run.events)
    await orch.send("Which word did I ask you to remember earlier in this conversation? Reply with that word only. "
                    "Use no tools.")
    end, _ = await answer_turn(orch, run)
    checks.append(("--sessions: the window stayed in the session it was in",
                   bool(end and end.status == "completed") and RECALL_WORD in _reply(run, mark)
                   and not any(isinstance(e, SessionReady) and e.session_id != session_id for e in run.events[mark:])))
    unexpected = [e for e in run.events[first:] if isinstance(e, CallFailed) and e is not refused]
    checks.append(("--sessions: no other CallFailed", not unexpected))


class CompactCalls:
    """How many `thread/compact/start` calls the adapter wrote, counted from the wire log. Nothing of it is
    printed."""

    def __init__(self) -> None:
        self.written = 0

    def wire(self, direction: str, obj: Any) -> None:
        if direction == "out" and isinstance(obj, dict) and obj.get("method") == COMPACT:
            self.written += 1


async def commands_check(orch: CodexOrchestrator, run: Run, compacts: CompactCalls,
                         checks: list[tuple[str, bool]]) -> None:
    """--commands: `/rename`, then `/compact` between turns with a word to recall across it, then `/compact`
    asked for while a long reply runs."""
    first = len(run.events)

    # /rename: the name comes back in a repeated SessionReady, then one line.
    mark = len(run.events)
    await orch.run_command("rename", SESSION_NAME)
    said = await run.until(lambda e: isinstance(e, (Notice, CallFailed)), 30)
    part = run.events[mark:]
    named = [i for i, e in enumerate(part) if isinstance(e, SessionReady) and e.name == SESSION_NAME]
    checks.append(("--commands: rename sent SessionReady again with the name, then one line",
                   bool(named) and isinstance(said, Notice) and said.text == NAMED.format(name=SESSION_NAME)
                   and named[0] < part.index(said)))

    # /compact between turns: one abc turn, its two lines, usage, and the word still known after it.
    await orch.send(REMEMBER_COMPACT)
    end, _ = await answer_turn(orch, run)
    checks.append(("--commands: the turn to remember completed", bool(end and end.status == "completed")))
    mark, written = len(run.events), compacts.written
    await orch.run_command("compact", "")
    end = await run.until(lambda e: isinstance(e, TurnEnded), 180)
    part = run.events[mark:]
    lines = [e.event.text for e in part if isinstance(e, Activity) and e.event.kind == "notice"]
    checks.append(("--commands: compact wrote thread/compact/start once", compacts.written == written + 1))
    one_turn = sum(isinstance(e, TurnStarted) for e in part) == 1 and sum(isinstance(e, TurnEnded) for e in part) == 1
    checks.append(("--commands: compact was one turn, started and completed",
                   one_turn and bool(end and end.status == "completed")))
    checks.append(("--commands: compact said it was compacting, then that it had",
                   lines[:1] == [COMPACTING] and any("compacted" in (t or "") for t in lines[1:])))
    checks.append(("--commands: usage arrived during the compaction",
                   any(isinstance(e, UsageUpdated) and e.context_used is not None for e in part)))
    mark = len(run.events)
    await orch.send("Which word did I ask you to remember? Reply with only that word. Use no tools.")
    end, _ = await answer_turn(orch, run)
    checks.append(("--commands: a turn after the compaction recalls the word",
                   bool(end and end.status == "completed") and COMPACT_WORD in _reply(run, mark)))

    # /compact while a long reply runs: nothing written, the wait line, and the turn ends by itself.
    mark, written = len(run.events), compacts.written
    await orch.send(LONG_LIST)
    piece = await run.until(lambda e: isinstance(e, TurnEnded)
                            or (isinstance(e, Activity) and e.event.kind == "message_delta"), 150)
    refused: str | None = None
    if isinstance(piece, Activity):
        try:
            await orch.run_command("compact", "")
        except Busy as exc:
            refused = str(exc)
    end = piece if isinstance(piece, TurnEnded) else await run.until(lambda e: isinstance(e, TurnEnded), 150)
    checks.append(("--commands: compact during a turn gave the wait line", refused == COMPACT_WAIT))
    checks.append(("--commands: compact during a turn wrote nothing", compacts.written == written))
    checks.append(("--commands: the running turn completed by itself, not interrupted",
                   bool(end and end.status == "completed")))
    checks.append(("--commands: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))


class ReviewCalls:
    """How many `review/start` calls the adapter wrote, counted from the wire log. Nothing of it is printed."""

    def __init__(self) -> None:
        self.written = 0

    def wire(self, direction: str, obj: Any) -> None:
        if direction == "out" and isinstance(obj, dict) and obj.get("method") == REVIEW:
            self.written += 1


def make_review_folder(cwd: Path) -> str | None:
    """--review: makes `cwd` a Git repository with one committed file and an uncommitted change to it, before the
    session starts. The identity is made up and passed on the command line, and git reads no config of the
    machine's for these calls. Returns a line saying what failed, or None."""
    identity = ["-c", f"user.name={REVIEW_NAME}", "-c", f"user.email={REVIEW_EMAIL}"]
    with tempfile.TemporaryDirectory(prefix="chat-codex-live-git-") as empty:
        no_config = Path(empty) / "gitconfig"  # an empty global config, in place of the machine's
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(no_config))
        try:
            no_config.write_text("", encoding="utf-8")
            if any(cwd.iterdir()):
                return f"--review needs an empty working folder, and {cwd} is not"
            (cwd / REVIEW_FILE).write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            for args in (["init", "-q"], ["add", REVIEW_FILE], ["commit", "-q", "-m", "one file"]):
                subprocess.run(["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True,
                               timeout=30)
            (cwd / REVIEW_FILE).write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        except (OSError, subprocess.SubprocessError) as exc:
            return f"--review could not make its Git folder: {exc}"
    return None


async def review_check(orch: CodexOrchestrator, run: Run, reviews: ReviewCalls,
                       checks: list[tuple[str, bool]]) -> None:
    """--review: `/review` of the uncommitted change made before the session started, then `/review` against a
    branch that does not exist."""
    first = len(run.events)
    mark, written = len(run.events), reviews.written
    await orch.run_command("review", "")
    end, _ = await answer_turn(orch, run, 600)
    part = run.events[mark:]
    checks.append(("--review: review/start written once", reviews.written == written + 1))
    one_turn = sum(isinstance(e, TurnStarted) for e in part) == 1 and sum(isinstance(e, TurnEnded) for e in part) == 1
    checks.append(("--review: the review was one turn, started and completed",
                   one_turn and bool(end and end.status == "completed")))
    lines = [e.event.text for e in part if isinstance(e, Activity) and e.event.kind == "notice"]
    checks.append(("--review: the turn opened with the line saying what is reviewed", lines[:1] == [REVIEWING]))
    messages = [e.event.text or "" for e in part if isinstance(e, Activity) and e.event.kind == "message"]
    texts = [e.event.text or "" for e in part if isinstance(e, Activity)]
    checks.append(("--review: the review's text arrived once and is not empty",
                   len(messages) == 1 and bool(messages[0].strip()) and texts.count(messages[0]) == 1))
    if NV is not None:  # Codex resends the saved history with each turn: one NVIDIA refuses would fail this one
        await orch.send(FIRST_MESSAGE)
        after, _ = await answer_turn(orch, run)
        checks.append(("--nvidia --review: a turn after the review completed",
                       bool(after and after.status == "completed")))

    mark, written = len(run.events), reviews.written
    await orch.run_command("review", REVIEW_NO_BRANCH)
    said = await run.until(lambda e: isinstance(e, (Notice, TurnStarted, CallFailed)), 30)
    checks.append(("--review: a branch that does not exist was refused with the plain line",
                   isinstance(said, CallFailed) and said.call == "run_command"
                   and said.message == NO_BRANCH.format(name=REVIEW_NO_BRANCH)))
    checks.append(("--review: a branch that does not exist wrote nothing", reviews.written == written))
    checks.append(("--review: no other CallFailed",
                   [e for e in run.events[first:] if isinstance(e, CallFailed)] == [said]))


async def plan_check(orch: CodexOrchestrator, run: Run, mode_now: str, cwd: Path,
                     checks: list[tuple[str, bool]]) -> None:
    """--plan: plan mode, a plan approved with yes and carried out in the same abc turn."""
    first = len(run.events)
    notes = cwd / "notes.txt"
    if notes.exists():
        checks.append(("--plan: the working folder had no notes.txt of its own", False))
        return
    notes.write_text("walnut\n", encoding="utf-8")
    if mode_now != PLAN:
        await orch.set_mode(PLAN)
        event = await run.until(lambda e: isinstance(e, (StateChanged, CallFailed)), 60)
        checks.append(("--plan: switched to plan", isinstance(event, StateChanged) and event.mode == PLAN))
    back = mode_after_plan(mode_now if mode_now != PLAN else None)
    await orch.send(f"Plan how to add a second line reading '{PLAN_LINE}' to notes.txt in this folder.")
    approval = None
    while True:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)), 300)
        if isinstance(event, ApprovalRequested) and event.kind == "plan":
            approval = event
            break
        if not isinstance(event, ApprovalRequested):
            break  # the turn ended, or the wait gave up, with no plan to approve
        deny = next(o.id for o in event.options if o.kind == "deny")
        await orch.answer(event.request_id, deny)  # a question: no answer, and Codex goes on
    checks.append(("--plan: a plan approval came", approval is not None))
    if approval is None:
        if not any(isinstance(e, TurnEnded) for e in run.events[first:]):
            await orch.interrupt()
            await run.until(lambda e: isinstance(e, TurnEnded), 60)
        return
    checks.append(("--plan: the plan cannot be edited", not approval.can_edit_input))
    if NV is not None:  # yes starts a new Codex turn at once: on NVIDIA it waits as a person reading the plan would
        await asyncio.sleep(NV_PACE)
    await orch.answer(approval.request_id, "allow")
    while True:
        event = await run.until(lambda e: isinstance(e, (ApprovalRequested, TurnEnded)), 300)
        if not isinstance(event, ApprovalRequested):
            break
        about_notes = "notes.txt" in f"{event.title} {event.detail or ''}"
        await orch.answer(event.request_id, "allow" if about_notes else "deny")
    await run.until(lambda e: False, 3, quiet=True)  # a second TurnEnded or a late CallFailed has a moment to come
    ended = [e for e in run.events[first:] if isinstance(e, TurnEnded)]
    checks.append(("--plan: exactly one TurnEnded for the whole turn, completed",
                   len(ended) == 1 and ended[0].status == "completed"))
    text = notes.read_text(encoding="utf-8", errors="replace")
    checks.append(("--plan: notes.txt now holds the line", PLAN_LINE in text))
    checks.append((f"--plan: a StateChanged back to {back}",
                   any(isinstance(e, StateChanged) and e.mode == back for e in run.events[first:])))
    checks.append(("--plan: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))


class CodexSettings:
    """The settings Codex last reported in `thread/settings/updated`, kept from the wire log. Nothing of it is
    printed: the full settings also hold the working folder."""

    def __init__(self) -> None:
        self.seen = 0
        self.last: dict[str, Any] = {}

    def wire(self, direction: str, obj: Any) -> None:
        if direction == "in" and isinstance(obj, dict) and obj.get("method") == "thread/settings/updated":
            settings = (obj.get("params") or {}).get("threadSettings")
            if isinstance(settings, dict):
                self.seen += 1
                self.last = settings

    async def after(self, seen: int, seconds: float = 10) -> bool:
        """Waits for a notification later than the `seen`th; Codex sends it right after its reply."""
        end = time.monotonic() + seconds
        while self.seen <= seen and time.monotonic() < end:
            await asyncio.sleep(0.05)
        return self.seen > seen


async def switch_check(orch: CodexOrchestrator, run: Run, ready: SessionReady, codex: CodexSettings,
                       checks: list[tuple[str, bool]]) -> None:
    """--switch: the effort, the model and the mode switched and switched back, then a short turn."""
    first = len(run.events)
    state = {"model": ready.model, "effort": ready.effort, "mode": ready.mode}

    async def switch(call: str, *args: str, want: dict[str, str]) -> None:
        seen = codex.seen
        await getattr(orch, call)(*args)
        event = await run.until(lambda e: isinstance(e, (StateChanged, CallFailed)), 60)
        name = f"--switch: {call}({', '.join(args)})"
        ok = isinstance(event, StateChanged) and all(getattr(event, k) == v for k, v in want.items())
        checks.append((f"{name} came back as StateChanged with {want}", ok))
        if isinstance(event, StateChanged):
            state.update({k: v for k, v in (("model", event.model), ("effort", event.effort),
                                            ("mode", event.mode)) if v is not None})
        reported = await codex.after(seen)
        mode = MODES.get(str(state["mode"]))
        held = codex.last
        agrees = (reported and mode is not None and held.get("model") == state["model"]
                  and held.get("effort") == state["effort"] and held.get("approvalPolicy") == mode.approval_policy
                  and (held.get("sandboxPolicy") or {}).get("type") == SANDBOX_POLICY[mode.sandbox])
        checks.append((f"{name}: Codex reports the settings the adapter holds", bool(agrees)))

    model = next((m for m in ready.capabilities.models if m.id == ready.model), None)
    offered = (model.efforts if model and model.efforts else ("low", "medium", "high"))
    other_effort = next((e for e in offered if e != state["effort"]), None)
    if other_effort is None:
        print("   (--switch: the model offers no other effort; effort not switched)")
    else:
        await switch("set_effort", other_effort, want={"effort": other_effort})

    others = [m.id for m in ready.capabilities.models if m.id != ready.model]
    if not others or not ready.model:
        print("   (--switch: no other model listed; model not switched)")
    else:
        await switch("set_model", others[0], want={"model": others[0]})
        await switch("set_model", ready.model, want={"model": ready.model})

    start_mode = str(ready.mode)
    other_mode = "ask" if start_mode != "ask" else DEFAULT_MODE
    await switch("set_mode", other_mode, want={"mode": other_mode})
    await switch("set_mode", start_mode, want={"mode": start_mode})

    await orch.send(FIRST_MESSAGE)
    while True:
        end = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), 150)
        if not isinstance(end, ApprovalRequested):
            break
        await orch.answer(end.request_id, "deny")
    checks.append(("--switch: a short turn after the switches completed", bool(end and end.status == "completed")))
    checks.append(("--switch: no CallFailed", not any(isinstance(e, CallFailed) for e in run.events[first:])))


async def nvidia_no_key_check(nv: NvidiaRun, cwd: Path, checks: list[tuple[str, bool]]) -> None:
    """--nvidia: a start whose settings name a key variable that is not set ends at once with the line naming it,
    and starts no process. Spends nothing. It is built as the main run is, with the temp bridge variables, and with
    a Codex that does not exist: a key check that broke would end the start with another line and start nothing."""
    unset = not any(name.upper() == NV_NO_KEY_VAR for name in os.environ)
    checks.append((f"--nvidia no key: {NV_NO_KEY_VAR} is not set", unset))
    if not unset:
        return
    orch = NvidiaOrchestrator(settings=replace(nv.settings, nvidia_key_env=NV_NO_KEY_VAR), bridge_env=nv.want,
                              codex_bin=str(cwd / "no-such-codex.exe"))
    run = Run(orch)
    try:
        await orch.start(SessionOptions(cwd=str(cwd)))
        ended = await run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 30)
        checks.append(("--nvidia no key: the start ends failed_to_start with the line naming the variable",
                       isinstance(ended, SessionEnded) and ended.reason == "failed_to_start"
                       and ended.error == NO_KEY.format(name=NV_NO_KEY_VAR)))
        checks.append(("--nvidia no key: no process was started", orch._peer is None))
    finally:
        await orch.close()
        await run.until(lambda e: isinstance(e, SessionEnded), 5, quiet=True)


async def nvidia_start_checks(orch: CodexOrchestrator, run: Run, ready: SessionReady, nv: NvidiaRun,
                              checks: list[tuple[str, bool]]) -> None:
    """--nvidia, before the first turn: the one configured model, no images, and the bridge listed and ready."""
    models = [m.id for m in ready.capabilities.models]
    checks.append(("--nvidia: one model listed, the configured NVIDIA model",
                   models == [resolve_nvidia_model(nv.settings, None)]))
    checks.append(("--nvidia: images are not offered", not ready.capabilities.images))
    written = nv.written
    try:
        await orch.send(FIRST_MESSAGE, [ImageAttachment(data=b"\x89PNG\r\n\x1a\n", media_type="image/png")])
        refused: str | None = None
    except Unsupported as exc:
        refused = str(exc)
    checks.append(("--nvidia: a message with an image is refused before anything is written",
                   refused == NO_IMAGES and nv.written == written))

    def bridge_ready(e: Any) -> bool:
        return isinstance(e, SessionReady) and any(s.name == "agent-bridge" and s.status == "ready"
                                                   for s in e.mcp_servers)

    found = next((e for e in run.events if bridge_ready(e)), None) or await run.until(bridge_ready, 60)
    checks.append(("--nvidia: the session lists agent-bridge and it reaches ready", found is not None))


def _metadata_warnings(run: Run, first: int) -> int:
    return sum(1 for e in run.events[first:] if isinstance(e, Activity) and e.event.kind == "notice"
               and (e.event.text or "").startswith(NV_METADATA))


def usage_ran(events: list[Any]) -> bool:
    """Whether the events hold a completed call of the bridge's `usage` tool with the tool's own reply: a JSON
    object with its `totals`. A failed call, or one whose reply is an error, does not count."""
    for event in events:
        if not (isinstance(event, Activity) and event.event.kind == "tool_result"
                and event.event.tool == "agent-bridge.usage" and event.event.status == "completed"):
            continue
        try:
            reply = json.loads(event.event.output or "")
        except ValueError:
            continue
        if isinstance(reply, dict) and "totals" in reply:
            return True
    return False


async def nvidia_usage_turn(orch: CodexOrchestrator, run: Run, bridge_state: Path,
                            checks: list[tuple[str, bool]]) -> None:
    """--nvidia: a turn that calls the bridge's `usage` tool runs it to its own reply with no approval asked, the
    bridge's database is in the temp state folder with the bridge registered in it, and the metadata warning is
    not shown again in the session."""
    mark = len(run.events)
    await orch.send(USAGE_ASK)
    end, asked = await answer_turn(orch, run)
    checks.append(("--nvidia: the bridge's usage ran to its own reply with no approval asked",
                   bool(end and end.status == "completed" and usage_ran(run.events[mark:]) and not asked)))
    owners = await asyncio.to_thread(bridge_owners_since, bridge_state, 0.0, "--nvidia")
    checks.append(("--nvidia: the bridge's database is in the temp state folder and the bridge is registered there",
                   (bridge_state / "bridge.db").exists() and bool(owners)))
    checks.append(("--nvidia: the metadata warning is not shown again in the session's second turn",
                   _metadata_warnings(run, mark) == 0))


async def main() -> int:
    """Runs the checks (`run_checks`). With --nvidia the real homes are compared here too when the run did not get
    to it: a run that ends with an exception still prints the guard's results and the exception goes on, and one
    that returns early exits with 1 when the guard fails."""
    homes: list[RealHomes] = []
    try:
        code = await run_checks(homes)
    except BaseException:
        compare_left(homes)
        raise
    return code if compare_left(homes) else (code or 1)


def compare_left(homes: list[RealHomes]) -> bool:
    """Prints the guard's results when the run did not compare the real homes itself. False when one failed; a home
    that cannot be read again is a failure, never an exception, so it cannot hide the run's own."""
    if not homes or homes[0].compared:
        return True
    try:
        results = homes[0].checks()
    except OSError as exc:
        results = [(f"--nvidia guard: the real homes could not be read again ({exc})", False)]
    for name, ok in results:
        print(("PASS " if ok else "FAIL ") + name)
    return all(ok for _, ok in results)


async def run_checks(homes: list[RealHomes]) -> int:
    """The run. With --nvidia the guard of the real homes is put in `homes` before anything starts."""
    global NV
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--cwd")
    ap.add_argument("--mode", default=DEFAULT_MODE, choices=sorted(MODES))
    ap.add_argument("--isolate-bridge", action=argparse.BooleanOptionalAction, default=True,
                    help="give the bridge server Codex starts a temp state folder (default on)")
    ap.add_argument("--switch", action="store_true",
                    help="also switch the effort, the model and the mode and back, then run a short turn (default off)")
    ap.add_argument("--plan", action="store_true",
                    help="also plan a one-line change in plan mode, approve it and check it was made (default off)")
    ap.add_argument("--job", action="store_true",
                    help="also run two bridge jobs, stop one from its row and leave one for close (default off)")
    ap.add_argument("--stop", action="store_true",
                    help="also stop a turn during a long command and check the command ends (default off)")
    ap.add_argument("--steer", action="store_true",
                    help="also send messages into running turns and refuse a command with a message, in ask mode "
                         "for that part; three more turns, so it spends a little more Codex quota (default off)")
    ap.add_argument("--reopen", action="store_true",
                    help="also reopen the session after close with resume, try a second window, and find it with "
                         "continue; three more turns (default off)")
    ap.add_argument("--commands", action="store_true",
                    help="also rename the session, compact it between turns and recall a word across that, and "
                         "ask to compact while a long reply runs; three more turns and a compaction (default off)")
    ap.add_argument("--review", action="store_true",
                    help="also make the working folder a Git folder with an uncommitted change, review it, and ask "
                         "for a review against a branch that does not exist; one review turn (default off)")
    ap.add_argument("--sessions", action="store_true",
                    help="also start a fresh session in the same window, list the sessions, open the first again by "
                         "id and try an id with no session; four more turns (default off)")
    ap.add_argument("--sub-agents", action="store_true",
                    help="also have Codex start one of its own sub-agents and wait for it, then stop a turn while "
                         "another runs a long command; two more turns (default off)")
    ap.add_argument("--nvidia", action="store_true",
                    help="run the same steps on the NVIDIA route, with a temp NVIDIA home and a bridge that can start "
                         "no real CLI; spends NVIDIA's hosted model only (default off)")
    args = ap.parse_args()
    if args.nvidia and not args.isolate_bridge:
        print("--nvidia hands the bridge only temp folders and programs that do not exist: drop --no-isolate-bridge.",
              file=sys.stderr)
        return 2
    if args.nvidia and args.job:
        print("--job runs Claude jobs, which --nvidia never spends: drop --job.", file=sys.stderr)
        return 2
    if args.review and args.cwd:
        print("--review makes its own Git folder in a new temp folder: drop --cwd.", file=sys.stderr)
        return 2
    if args.job and not args.isolate_bridge:
        print("--job reads and cancels bridge jobs, so it runs only with the temp state folder: "
              "drop --no-isolate-bridge.", file=sys.stderr)
        return 2
    if args.reopen and not args.isolate_bridge:
        print("--reopen reads the bridge's database, so it runs only with the temp state folder: "
              "drop --no-isolate-bridge.", file=sys.stderr)
        return 2
    if args.sessions and not args.isolate_bridge:
        print("--sessions checks that every new thread got the temp state folder, so it runs only with it: "
              "drop --no-isolate-bridge.", file=sys.stderr)
        return 2
    real: RealHomes | None = None
    if args.nvidia:
        try:
            real = RealHomes()  # first, before any folder is made or anything starts
        except OSError as exc:
            print(f"FAIL --nvidia guard: the real homes could not be read ({exc})")
            return 1
        homes.append(real)
    cwd = Path(args.cwd) if args.cwd else Path(tempfile.mkdtemp(prefix="chat-codex-live-"))
    cwd.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="chat-codex-live-state-"))
    bridge_state: Path | None = None
    if args.isolate_bridge:
        bridge_state = Path(tempfile.mkdtemp(prefix="chat-codex-live-bridge-"))
    if args.review:
        problem = make_review_folder(cwd)
        if problem:
            print(problem, file=sys.stderr)
            return 1
    if args.nvidia:
        assert bridge_state is not None
        home = Path(tempfile.mkdtemp(prefix="chat-codex-live-nvidia-home-"))
        missing = Path(tempfile.mkdtemp(prefix="chat-codex-live-nvidia-")) / "missing"
        want = {"AGENT_BRIDGE_STATE_DIR": str(bridge_state), "AGENT_BRIDGE_NVIDIA_CODEX_HOME": str(home),
                **{name: str(missing / program) for name, program in MISSING_PROGRAMS}}
        if any((missing / program).exists() for _, program in MISSING_PROGRAMS):
            print("--nvidia: a program path meant not to exist does exist; nothing is started.", file=sys.stderr)
            return 1
        NV = NvidiaRun(replace(Settings.from_env(), nvidia_codex_home=home), want)
    codex_settings = CodexSettings()
    sub_left = False
    compacts = CompactCalls()
    reviews = ReviewCalls()
    threads = ThreadCalls(bridge_state)

    def wire(direction: str, obj: Any) -> None:
        codex_settings.wire(direction, obj)
        compacts.wire(direction, obj)
        reviews.wire(direction, obj)
        threads.wire(direction, obj)
        if NV is not None:
            NV.wire(direction, obj)

    def make() -> CodexOrchestrator:
        if NV is not None:
            return GatedNvidia(threads=threads, settings=NV.settings, bridge_env=NV.want, wire_log=wire,
                               bridge_state_dir=bridge_state)
        return CodexOrchestrator(bridge_env={"AGENT_BRIDGE_STATE_DIR": str(bridge_state)} if bridge_state else None,
                                 wire_log=wire, bridge_state_dir=bridge_state)

    orch = make()
    session_id: str | None = None
    job_ids: list[str] = []
    full = args.mode == "full-access"  # abc starts it only with --dangerously-skip-permissions
    options = SessionOptions(cwd=str(cwd), model=args.model, effort=args.effort, mode=None if full else args.mode,
                             skip_permissions=full, env={"AGENT_BRIDGE_STATE_DIR": str(state)})
    never_asks = MODES[args.mode].approval_policy == "never"
    print(f"cwd {cwd}  mode {args.mode}  isolated bridge {args.isolate_bridge}"
          + ("  route nvidia" if NV is not None else ""))
    checks: list[tuple[str, bool]] = []
    stopped_early = False
    if NV is not None:
        await nvidia_no_key_check(NV, cwd, checks)
    run = Run(orch)
    pid = None
    try:
        await orch.start(options)
        pid = orch._peer.pid if orch._peer else None
        ready = await run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
        checks.append(("SessionReady after the handshake", isinstance(ready, SessionReady)))
        if NV is not None:
            # The precondition: the first thread/start handed the bridge every isolation variable. Else nothing is
            # sent: the session is closed and the checks so far are printed.
            first_ok = bool(threads.isolated) and threads.isolated[0]
            checks.append(("--nvidia: the first thread/start handed the bridge the temp state folder, the temp NVIDIA "
                           "home and the three missing programs", first_ok))
            if not first_ok:
                raise StopRun("")
        if not isinstance(ready, SessionReady):
            if NV is not None:
                raise StopRun("")  # the guard checks still run
            return 1
        checks.append(("models listed", bool(ready.capabilities.models)))
        checks.append(("a session id and a version", bool(ready.session_id and ready.version)))
        checks.append((f"the session is in mode {args.mode}", ready.mode == args.mode))
        session_id = ready.session_id
        if NV is not None:
            await nvidia_start_checks(orch, run, ready, NV, checks)

        turn_one = len(run.events)
        await orch.send(FIRST_MESSAGE)
        while True:
            end = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), 150)
            if not isinstance(end, ApprovalRequested):
                break
            await orch.answer(end.request_id, "deny")  # a turn that asks is never left waiting
        asked = [e for e in run.events if isinstance(e, ApprovalRequested)]
        if never_asks:
            checks.append(("no approval asked in a mode that never asks", not asked))
        replies = [e.event.text for e in run.events if isinstance(e, Activity) and e.event.kind == "message"]
        checks.append(("the turn completed", bool(end and end.status == "completed")))
        checks.append(("the reply streamed as message_delta", run.deltas > 0))
        checks.append(("the reply says ok", bool(replies and "ok" in replies[-1].lower())))
        checks.append(("the turn carries token counts", bool(end and end.usage)))
        if NV is not None:
            checks.append(("--nvidia: the metadata warning was shown at most once in the turn",
                           _metadata_warnings(run, turn_one) <= 1))

        await orch.refresh_usage()
        usage = await run.until(lambda e: isinstance(e, UsageUpdated) and e.context_size is not None, 30)
        checks.append(("context meter after the refresh", bool(usage and usage.context_used)))
        if NV is not None and bridge_state is not None:
            await nvidia_usage_turn(orch, run, bridge_state, checks)

        if args.switch:
            await switch_check(orch, run, ready, codex_settings, checks)
        if args.plan:
            await plan_check(orch, run, str(ready.mode), cwd, checks)  # --switch ends in the starting mode
        if args.job:
            job_ids = await job_check(orch, run, checks)
        if args.stop:
            await stop_check(orch, run, checks)
        if args.steer:
            modes = [e.mode for e in run.events if isinstance(e, StateChanged) and e.mode is not None]
            await steer_check(orch, run, modes[-1] if modes else str(ready.mode), checks)
        if args.commands:
            await commands_check(orch, run, compacts, checks)
        if args.review:
            await review_check(orch, run, reviews, checks)
        if args.sub_agents:
            await sub_agents_check(orch, run, checks)
        if args.sessions and session_id and bridge_state is not None:
            await sessions_check(orch, run, session_id, bridge_state, threads, checks)
        if args.reopen:
            await orch.send(REMEMBER)
            end, _ = await answer_turn(orch, run)
            checks.append(("--reopen: the turn to remember completed", bool(end and end.status == "completed")))
        if args.sub_agents and not args.reopen:  # last of all: a turn and a sub-agent's command run at the close
            sub_left = await sub_agent_exit_start(orch, run, checks)
    except StopRun as exc:  # only --nvidia raises it
        stopped_early = True
        if str(exc):
            checks.append((str(exc), False))
    finally:
        closing = len(run.events)
        await orch.close()
        tail = await run.until(lambda e: isinstance(e, SessionEnded), 15)
        checks.append(("SessionEnded after close", isinstance(tail, SessionEnded)))
        if sub_left:
            checks.append(("--sub-agents exit: no process of its command is left after the close",
                           await processes_become(lambda found: not found, 15, SUB_NUMBER_EXIT)))
        if args.job and bridge_state is not None:
            checks.append(("--job: close sent no CallFailed",
                           not any(isinstance(e, CallFailed) for e in run.events[closing:])))
            running: list[str] | None = None
            deadline = time.monotonic() + 15  # the bridge writes a cancelled job's row as its CLI ends
            while True:
                running = await asyncio.to_thread(bridge_jobs_left_running, bridge_state)
                if (running is not None and not any(j in job_ids for j in running)) or time.monotonic() > deadline:
                    break
                await asyncio.sleep(0.5)
            left = [j for j in running or [] if j in job_ids]
            checks.append(("--job: no job of the session is left queued or running",
                           bool(job_ids) and running is not None and not left))
        if pid:
            from agent_bridge.process_control import is_pid_alive

            checks.append(("no process left behind", not is_pid_alive(pid)))
        servers = {server.name for e in run.events if isinstance(e, SessionReady) for server in e.mcp_servers}
        if bridge_state is not None and "agent-bridge" in servers:
            checks.append(("the bridge opened the temp state folder", (bridge_state / "bridge.db").exists()))
    if args.reopen and session_id and bridge_state is not None and not stopped_early:
        try:
            await reopen_check(make, options, session_id, bridge_state, checks)
        except StopRun as exc:
            checks.append((str(exc), False))
    if NV is not None and real is not None:  # last: every thread call isolated, and the real homes untouched
        checks.append(("--nvidia: every thread/start and thread/resume handed the bridge every isolation variable",
                       bool(threads.isolated) and all(threads.isolated) and not threads.held_back))
        await asyncio.sleep(2)  # a bridge that was ending has a moment to have touched anything it would
        checks.extend(real.checks())
    failed = 0
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
        failed += not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""The providers reached with a key (`backends/keyed.py`) as chat orchestrators: the Codex route (`codex.py`) with a
provider preset and a Codex home of its own. NVIDIA's hosted models first; OpenRouter's free models the same way, with
its locks (the end of this docstring).

    abc --orchestrator nvidia
    abc --orchestrator openrouter

starts `codex app-server --stdio` as the Codex route does, with the bridge's own settings of the provider (`Settings`
in `config.py`, the provider in `backends/keyed.py`): the model, the effort, the API key's variable, the base URL and
the Codex home. Everything the Codex route does it does here, as its docstring says; only what differs is said
below, for NVIDIA, and for OpenRouter where it differs again.

What Codex 0.172.0 was seen to do, recorded with the bridge's NVIDIA flags, a temp Codex home and a temp bridge
state folder (`tests/fixtures/chat/nvidia/`):

- `account/read` replies `{"account": null, "requiresOpenaiAuth": false}`, so the check for a Codex that is not
  logged in passes. `model/list` lists OpenAI's models only, never the NVIDIA one.
- `thread/start` with no `model` picks an OpenAI model, and every turn then fails (404): the model must be named.
  Its reply has `reasoningEffort` null. An effort on `turn/start` is applied and saved with the thread: a thread
  reopened later with no model comes back with its NVIDIA model and that effort.
- Every turn sends one `warning`, "Model metadata for `<model>` not found. Defaulting to fallback metadata; this
  can degrade performance and cause issues.", right after `turn/start` is written (before its reply or after
  it), the same text every turn. Each `thread/start` also sent a warning "Under-development features enabled:
  prefer_mxc ..." unless Codex is started with `-c suppress_unstable_features_warning=true`; with it none came.
- `agentMessage` items have `phase` null, and reasoning comes as `item/reasoning/textDelta`.
- `thread/tokenUsage/updated` carries `modelContextWindow` 258400: Codex's fallback for a model it has no
  metadata for. Codex compacts by it too, so it is shown as it is.
- `account/rateLimits/updated` comes each turn with every field null, and `account/rateLimits/read` is refused
  (-32600 "codex account authentication required to read rate limits").
- A `localImage` input fails the turn ("Received multimodal data but multimodal processing is not enabled").
- The NVIDIA home has no bridge set up. The Codex route's config (only the bridge's `tools` and `env`) is refused
  on `thread/start` with -32600 "failed to load configuration: invalid transport in `mcp_servers.agent-bridge`",
  and the Codex route then sends it again without config, so the session would have no bridge and say nothing.
- The whole server in the thread's `config.mcp_servers.agent-bridge` works: `command`, `args`, `env`,
  `env_vars`, `tool_timeout_sec`, and `tools.<name>.approval_mode = "approve"`. Codex starts it for that thread
  (`mcpServer/startupStatus/updated` starting, then ready), its tools run with no approval asked, and a
  `thread/resume` carrying the same config starts it again: the config is not saved with the thread.
- Codex gives that server only a fixed list of system variables (PATH, USERPROFILE, APPDATA, TEMP and the like),
  then its `env`, then the variables `env_vars` names. CODEX_HOME does not reach it, nor any AGENT_BRIDGE_*
  variable, nor the key, unless named.
- A server whose command does not exist: the thread starts, then `mcpServer/startupStatus/updated` says
  `status` "failed" with `error` "MCP client for `agent-bridge` failed to start: MCP startup failed: The system
  cannot find the file specified. (os error 2)".
- With no key variable the start succeeds and the first turn fails ("Missing environment variable:
  `NVIDIA_API_KEY`."). A wrong key: five retries, then the turn fails with 401.

Sessions, recorded the same way with abc's exact wire for this route, in a home that also held the bridge's own
NVIDIA jobs (`codex exec`, run by the bridge in the same home):

- A bridge job's session has `originator` "codex_exec" and `source` "exec"; abc's own have "abc" and "vscode".
  `thread/list` for the folder with no `sourceKinds` leaves the jobs out (it lists interactive sources only); with
  `sourceKinds` ["cli", "vscode", "exec", "appServer"] it lists them with abc's own, newest first. A job run in a
  worktree has the worktree as its folder, so the project folder's list does not hold it, and it is left out.
- A job's session reopened with `thread/resume` and no model comes back with its own model and effort ("low"
  in the recording), its history reads with `thread/turns/list`, and a turn in it recalls the job's reply.
- In one process, `thread/start` for /clear (model named, the bridge's whole server) and `thread/resume` in the
  window (no model, the same server) both work, and the metadata warning comes again on the new session's turns.
- The bridge in a later session of the same process: Codex starts it for the first thread at once (starting, then
  ready, before any turn). For a thread /clear starts, and for one reopened in the window, it sends no status at
  `thread/start` or `thread/resume`: it starts the bridge only when the model first calls one of its tools, and
  starting and ready come inside that turn, right before the call. The tools work. A session that never calls one
  gets no status at all.
- A bridge that fails is reported at once for each thread (starting, then failed): for the thread /clear starts,
  after the `thread/start` reply; for a saved session opened in the window, before the `thread/resume` reply,
  while the switch is still under way.
- A bridge job still running (a `codex exec` in the same home): the list shows its session like any other
  (`status` notLoaded), `thread/read` reads it, and `thread/resume` is refused with -32600 "thread <id> already
  has an active writer", the words Codex uses for a session another window holds. The job went on and ended
  normally.

Codex's own sub-agents, recorded the same way (`kids*.jsonl`):

- The main thread has no `subAgentActivity` items. It has one `collabAgentToolCall` item per tool the main agent
  calls: `spawnAgent`, `wait` and `sendInput`. A `spawnAgent`'s `item/started` names no thread and no model; its
  `item/completed` has the sub-agent's thread in `receiverThreadIds`, its task in `prompt`, the model and
  `agentsStates`, and no `agentPath` and no name the main agent gives it. The sub-agent's own lines come on its
  thread right after: `turn/started`, its task as a `userMessage`, its items, messages with `phase` null (never
  `final_answer`), `turn/completed`.
- Its nickname: `thread/read` at the `spawnAgent` item was refused ("failed to read thread: thread-store internal
  error ..."); at the sub-agent's `turn/started` it gives `agentNickname`, with `agentPath` null. The main agent
  knows its sub-agents by these nicknames.
- `sendInput` names the thread in `receiverThreadIds` from its `item/started`, with the new task in `prompt`, and a
  new turn of the sub-agent's thread follows. `wait` names the threads waited for.
- Stop: the sub-agents go on after the main turn's interrupt; `turn/interrupt` of a sub-agent's own turn ends it
  `interrupted` with its command still running, which `thread/backgroundTerminals/list` lists and `terminate`
  ends. Told with a steer that the user stopped one ("The user stopped the sub-agent <its thread id>. ..."), the
  main agent took it, did not start that one again, and its wait for the other completed. One not waited for
  runs on after the main turn and ends with its own `turn/completed`, with nothing on the main thread.
- Sub-agents are not in `thread/list`. A reopened session's saved turn holds the `spawnAgent` and `wait` items.
- Handed the bridge's tools, the model often starts its helpers with the bridge's `run` instead: those are bridge
  job rows. The recordings asked for Codex's own tool by name.

So the sub-agents are the Codex route's, read from these items (`codex_children.py`, keyed on the item's shape and
not on the route): a `spawnAgent` makes one known, labelled with its task's first line; its nickname is asked for
at its first turn; a message with no phase is its run's answer; a `sendInput` gives it its next run; the step line
is "Started a sub-agent: ..." live and in a reopened session; x tells the main agent its thread id in the recorded
words. Stop, x, the counting at a switch and the rows are the Codex route's.

The plan approval, seen live the same way (the flow abc writes for it on this route is recorded in
`plan_approved.jsonl`):

- On the Codex route yes to a plan is three calls: `thread/prepareApprovedPlan` with the plan, whose reply is the
  prompt "Implement the plan."; one `thread/settings/update` leaving plan; `turn/start` with that prompt. Here that
  `turn/start` failed at once with NVIDIA's 400 "Failed to deserialize the JSON body into the target type: data did
  not match any variant of untagged enum InputItemWire", and so did every later turn of the session, also once it
  was reopened in a new process. A fresh session was not affected.
- `thread/prepareApprovedPlan` saves an item in the thread's history: a `function_call_output` named
  `proposed_plan` in namespace `agent`, holding the plan, with no `call_id`. Codex sends the whole history with
  every request; OpenAI's server takes that item, NVIDIA's does not.
- Without it (leave plan, then `turn/start` with "Implement the plan.") the model carried out the plan, the turn
  after it completed, and no `proposed_plan` item was saved. A plain turn after a plan turn, in plan or after
  leaving it, completes too.

What is built on it (`NvidiaOrchestrator`, a `CodexOrchestrator`):

- Settings. The constructor reads nothing, writes nothing and never raises (`cli.load_orchestrator` builds the
  object before anything is shown). It takes an optional `Settings` and the Codex route's own arguments; with
  none given, `Settings.from_env()` is read in `start()`, and a failure there ends the session `failed_to_start`
  with its message. The model is the provider's configured one (`KeyedProvider.model(settings, None)`), the
  effort its configured one (`KeyedProvider.effort`). An address that bills by use (NVIDIA's set to another host)
  ends the start `failed_to_start` with the line the bridge's jobs get (`paid.refusal`), unless the owner allowed it
  in abc's settings file; nothing is made and the key goes nowhere.
  The Codex started is `codex_bin` when given, else the settings' (`AGENT_BRIDGE_CODEX_BIN`), else the one on
  `PATH`, as for the bridge's own NVIDIA jobs.
  All this is done once the Codex route has checked the mode (`_before_launch`): a start with a mode that does
  not exist, or `full-access` without the flag that allows it, ends with the Codex route's line, reads no
  settings, makes no home and starts no process.
- The key, before anything starts. The key variable is looked for in the environment the child would get (the
  `base_env` given, else this process's, with the session's env on top). None: the session ends
  `failed_to_start` with one line (`NO_KEY`) and no process is started. The key's value is never written in a
  line, a log or the argv: Codex reads it from its environment, by the name its `-c` flags give.
- The launch (`launch`). `CODEX_HOME` is the NVIDIA home, made in `start()` after the key check, any CODEX_HOME
  already in the environment replaced (whatever its case on Windows). The `-c` values are those of
  `keyed.provider_flags`, then `suppress_unstable_features_warning=true`, then the `config_overrides` given. No
  `mcp_servers` at launch.
- The bridge, handed over whole (`bridge_server_config`). Every `thread/start` and `thread/resume` carries the
  whole server: the bridge's own command (`install_cmd.default_command()`, unless one is passed), its `env`
  (every AGENT_BRIDGE_* variable of the child's environment, the settings' state folder where that names none,
  `AGENT_BRIDGE_HOST_LIMIT_SECONDS` set to the same 600 in place of any value the environment gives, then
  `bridge_env`; a blank state folder names none, as the bridge reads it; out of all of them the two bridge-job
  markers, with which the bridge would refuse every run as nested, and the key variable should it be named so),
  the key variable in `env_vars`, `tool_timeout_sec` 600 (`hosts.WANTED_TIMEOUT_SECONDS`) and every bridge tool
  approved. So the bridge Codex starts reads the settings abc read, and keeps its waits within the limit Codex
  is given, which it cannot read from the NVIDIA home. When abc watches the bridge's jobs (`bridge_state_dir`
  given), it watches them in the state folder handed over (`handed_state_dir`), so both read one folder. A refused `thread/start` or `thread/resume`
  is never sent again without the config: the start ends with Codex's message, a switch in the window is
  refused.
- A bridge that does not start: when `agent-bridge` goes to `failed`, one `Notice` (`BRIDGE_FAILED`) with
  Codex's error, outside any turn; before the first `SessionReady` it comes right after it. Once per session
  opened (`_bridge_told`, reset at each switch done), never for another server: a later starting and failed of
  the same thread says nothing more, and the old session's failure never hides the new one's. A session /clear
  starts reports its own failure after the switch is done, so the line comes as above. One opened in the window
  reports it while the switch is on its way: the Codex route holds those lines and folds them into the server
  list, and the line comes once the switch is done, right after its `SessionReady` and its history
  (`_held_server_lines`), read from that session's own lines and never from the old session's servers. A bridge
  started late, inside a turn, says nothing unless it fails; a failure there would come as above, but none was
  recorded.
- The model list starts as one model, the configured one, with the bridge's efforts (low, medium, high, xhigh) and
  the configured effort as its default; Codex's OpenAI list is not offered. A model it does not have is sent as
  asked and takes any effort, as on the Codex route. So `model/list` is written at start-up as on the Codex route,
  but its reply is not waited for (`_ask_models`): `thread/start` follows the `account/read` reply alone.
- The endpoint's own list (`list_models`, given by abc's command line). Once the first `SessionReady` is out, one
  `GET <base_url>/models` with the key in the session's environment goes on a thread of its own, with a short
  timeout (`model_health.MODELS_TIMEOUT`), no redirect followed and the body bounded; nothing waits for it. NVIDIA's
  answer is OpenAI's shape, `{"object": "list", "data": [{"id", "object", "created", "owned_by"}, ...]}`, some
  entries with more (`supported_endpoints`, `model_type`). Left out: an entry whose `supported_endpoints` names
  neither chat nor responses, and one whose id has a word of a model that cannot chat (`model_health.NOT_CHAT`:
  embedding, rerank, reward, guard and safety, speech, image and video). The rest follow the configured model in the
  endpoint's order, each `LISTED_DESCRIPTION` (the list cannot say which work as coding agents: they need tool calls
  over the Responses API) with the configured one's efforts and default. When that changes the list, `SessionReady`
  goes again with it (contract rule 1), unless a session switch is on its way, whose own `SessionReady` carries it.
  A failure of any kind changes nothing and says nothing. The key is read from the environment for the call and
  kept nowhere.
- Which models answer. Once the record of which of the provider's models answer (`model_health`: the check abc runs
  once a day beside its reading of the lists, `fresh.check`, and what jobs and turns found) knows any of the listed
  ones, the list is in its order and words (`models_seen.by_health`): those known to work first, those refused
  last, each it knows of described by what it found and when; the endpoint's order stays within each. With nothing
  known the list reads as above. A session that opens on a model the record says is down, or not on the API Codex
  uses, gets one `Notice` right after its first `SessionReady` (`MODEL_REFUSED`): why, as of when, and the best model
  known to work by name, to pick with /model; the model is not changed. A turn that completes keeps its model as
  working in the record, and one that fails with the provider's refusal (`model_health.verdict`) keeps it as refused
  and gets the same line; each once a window for a model unless what is found of it changes, written on a thread
  of its own.
- Defaults only on a new session. A new session's `thread/start` (a plain start, `--continue` that finds none,
  /clear) names the model asked for, else the window's, else the configured one; at start-up its turns carry the
  effort asked for, else the configured one, which `SessionReady` reports. A reopened session gets only what was
  asked for (`--model`, `--effort`), and else comes back with its own model and effort.
- The metadata warning once: a `warning` whose text was shown in this session is not shown again. Only one
  actually shown counts (one with no turn open is dropped, as on the Codex route); a session switched to in the
  window starts afresh.
- No images: `Capabilities.images` is False, and `send` or `steer` with an image raises `Unsupported`
  (`NO_IMAGES`). Everything else in `Capabilities` is the Codex route's.
- Rate limits: nothing of its own. The all-null `account/rateLimits/updated` shows no limit, and `refresh_usage`,
  refused, gives the context meter only, as on the Codex route. The screen still asks after each turn; nothing
  waits on that read, so it costs a turn no time. `read_limits` (`/usage`) raises `Unsupported` (`NO_LIMITS`) and
  writes nothing.
- The picker lists the bridge's jobs: `list_sessions` sends `thread/list` with `sourceKinds` (`SOURCE_KINDS`)
  along with what the Codex route sends, and a job's row names the app Codex gives (`codex_exec`). `--continue`
  keeps the Codex route's list with no `sourceKinds`, so the jobs never fill its pages; it reopens only abc's own.
  A job's session opens like any other, in the window and with `--resume`, with no model and no effort.
- A session in use elsewhere: a `thread/resume` refused with "already has an active writer" may be a bridge job
  still running in it, so the line says so (`IN_USE` for a switch in the window, as `CallFailed("open_session")`;
  `IN_USE_AT_START` for `--resume`). The job is not touched. Every other refusal is the Codex route's line.
- Yes to a plan writes no `thread/prepareApprovedPlan` (`_plan_prompt`): the prompt is `IMPLEMENT_PLAN`, the one
  Codex gives, taken at once, so a reopened session still shows "You approved the plan." for the turn that
  carries it out. The rest is the Codex route's: the leaving update, then `turn/start` with that prompt, in the
  same abc turn, with its failure lines and its Stop. As no call waits for the prompt, the leaving update is
  already written when `answer` returns: a Stop right after yes ends the turn at once with no `turn/start`, and
  the session leaves plan when Codex confirms the update, as a Stop while leaving does on the Codex route. A
  session an earlier approval broke is not repaired and gets no line of its own.

The same for any provider (`NvidiaOrchestrator` takes its provider; NVIDIA's by default): its key variable, address
and Codex home are the provider's (`KeyedProvider.key_env_in`, `base_url_in`, `codex_home_in`), its launch flags those
every Codex on it gets (`keyed.provider_flags`), and the bridge handed over names its key in `env_vars`. No session of
abc's, on any route, is handed OpenRouter's keys (`codex.child_env`, `claude.host_env`), but this route's own Codex its
own key, which Codex keeps out of its shell (`shell_environment_policy.exclude`).

OpenRouter (`OpenRouterOrchestrator`), its free models only, as the bridge's `openrouter` backend runs them. Both
routes, this and NVIDIA's, were run for real by abc in print mode on 2026-12-20 (Codex 0.179, `wire_api="responses"`).

- The locks. Before Codex starts, the model the session opens on (`--model`, else the configured one) passes
  `keyed.guard`: the key's credit limit reads exactly 0 (`GET <base>/key`) and the model's id is a free one that the
  price list, read at most `keyed.PRICES_TTL` seconds before, prices at 0 in every price. Run off the event loop. A
  refusal ends the start `failed_to_start` with the guard's line: no home is made, Codex never starts, nothing goes to
  a model. A pass counts for `keyed.PRICES_TTL` seconds, as long as the price list is kept; after that the model passes
  the guard again before it is used, and so does each other model: a `/model` switch raises `OrchestratorError` with
  the line and changes nothing, and so do a message and a command of the route's (a reopened session comes back on its
  own model). A session whose model is not known (a reopened one Codex names none for) sends nothing: a message or a
  command raises `OrchestratorError` with `OPENROUTER_NO_MODEL` until one is picked with /model. The key goes in every
  check's request and is kept nowhere.
- The launch carries what a bridge job's does beside the provider's flags: Codex's review on the session's first model
  (`review_model`), never on Codex's own review model, and Codex's own sub-agents off whatever the window asked
  (`NO_OWN_AGENTS`), since a sub-agent may name a model of its own and no lock would stand in its way.
- The picker offers only ids the list prices at 0 and of the free kind (`model_health.offered`), working ones first
  (`models_seen.by_health`); the configured model leads only while it is one of them, or before the list is read.
- `/usage` (`read_limits`) reads the key on a thread: today's free requests as one window (`free_limits`, the day ends
  at 00:00 UTC; the share used, and the counts used and left in its `status`, which the window prints after it), or one `CallFailed` with the line when the key cannot be read or lock 2 refuses it. The picker's
  column of a window on another agent shows the same in its plan words (`fresh.py`).
- No images: which free models take one is not checked (`OPENROUTER_NO_IMAGES`).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

from agent_bridge import paid
from agent_bridge.backends import keyed, model_health
from agent_bridge.backends.keyed import NVIDIA, OPENROUTER, KeyedProvider, env_name_matches, strip_env_var
from agent_bridge.chat.codex import (
    BRIDGE_SERVER,
    BRIDGE_TOOLS,
    HELD_ELSEWHERE,
    LIMITS_STARTING,
    NO_OWN_AGENTS,
    NO_TOOL_SUGGEST,
    ROUTE_ARGS,
    CodexOrchestrator,
    child_env,
    own_agents_off,
)
from agent_bridge.chat import models_seen
from agent_bridge.chat.codex_history import IMPLEMENT_PLAN
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Capabilities,
    ImageAttachment,
    ModelChoice,
    Notice,
    OrchestratorError,
    RateLimit,
    SessionOptions,
    Unsupported,
    UsageUpdated,
)
from agent_bridge.chat.rpc import Reply, RpcClosed, RpcPeer
from agent_bridge.config import EffortLevel, Settings
from agent_bridge.host_limits import HOST_LIMIT_VAR
from agent_bridge.hosts import WANTED_TIMEOUT_SECONDS
from agent_bridge.nesting import ENV_PARENT_JOB, ENV_PARENT_OWNER
from agent_bridge.toolsvc import launch as tools_launch

NO_KEY = ("The NVIDIA route needs an API key in the environment variable {name}, and it is not set. Set it in the "
          "terminal that starts abc, then start abc again.")
BRIDGE_FAILED = "The bridge did not start, so its tools are missing from this session. Codex says: {error}"
NO_IMAGES = "NVIDIA's server takes no images, so this message cannot carry one. Send it without the image."
NO_LIMITS = "NVIDIA reports no limits."
NO_FAST = "NVIDIA offers no faster tier."  # the faster tier (contract rule 17)
OPENROUTER_NO_KEY = ("The OpenRouter route needs a key whose credit limit is 0 in the environment variable {name}, and "
                     "it is not set. Set it in the terminal that starts abc, then start abc again.")
OPENROUTER_NO_IMAGES = ("abc sends no images to OpenRouter's free models: which of them take one is not checked. Send "
                        "it without the image.")
OPENROUTER_NO_FAST = "OpenRouter's free models have no faster tier."
OPENROUTER_NO_MODEL = ("abc does not know which model this session is on, so it sends nothing to OpenRouter: pick a free "
                       "model with /model.")
OPENROUTER_DESCRIPTION = "OpenRouter's free model, as the bridge's settings name it"
FREE_REQUESTS, FREE_LABEL = "free_requests_today", "free requests today"  # the one window `/usage` shows for it
FREE_COUNTS = "{used} of {limit} used, {left} left"
LIMITS_READING = "abc is reading today's free requests from OpenRouter already: the answer comes in a moment."
LIMITS_NOT_READ = "OpenRouter's key check (GET /key) failed ({why}), so today's free requests are not known."
LIMITS_LATE = "OpenRouter did not answer within {seconds:g} seconds, so today's free requests were not read."
IN_USE = ("Codex session {id} is in use elsewhere: a bridge job may still be running in it, or another window has it "
          "open. Try again when it is done.")
IN_USE_AT_START = ("Codex session {id} is in use elsewhere: a bridge job may still be running in it, or another "
                   "window has it open. Wait until it is done, then start abc again.")
MODEL_REFUSED = "{model} {why} as of {when}, so messages to it fail. {offer}"
OFFER = "{other} is known to work: pick it with /model."
NO_OFFER = "No other {provider} model is known to work yet."

# The kinds of session the picker lists: Codex's default leaves out `exec`, the bridge's own jobs.
SOURCE_KINDS: tuple[str, ...] = ("cli", "vscode", "exec", "appServer")

# Codex warns of its features still being built at every `thread/start` unless told not to.
# Codex's own list of skills, off where abc gives its own (`skills.py`): shown both, these models saw only Codex's
NO_OWN_SKILLS = "skills.include_instructions=false"
SUPPRESS_UNSTABLE = "suppress_unstable_features_warning=true"
# The bridge's own efforts, the same for any model of a provider reached with a key.
EFFORTS: tuple[str, ...] = get_args(EffortLevel)
BRIDGE_PREFIX = "AGENT_BRIDGE_"
STATE_DIR_VAR = "AGENT_BRIDGE_STATE_DIR"
MODEL_DESCRIPTION = "NVIDIA's hosted model, as the bridge's settings name it"
LISTED_DESCRIPTION = "Offered to your key; untested as a coding agent"


def codex_home(settings: Settings, provider: KeyedProvider = NVIDIA) -> Path:
    """The Codex home of the provider's route, kept apart from Codex's own."""
    return provider.codex_home_in(settings)


def launch(settings: Settings, base: Sequence[str], *, environ: Mapping[str, str],
           config_overrides: Sequence[str] = (), extra_args: Sequence[str] = (),
           is_windows: bool | None = None, provider: KeyedProvider = NVIDIA,
           model: str | None = None) -> tuple[list[str], dict[str, str]]:
    """The argv and the environment Codex is started with on the provider's route. Reads and writes nothing.

    The argv is `base`, the route's arguments, then as `-c` values those of `keyed.provider_flags` (`model` is the
    one a guarded provider's review runs on), then `SUPPRESS_UNSTABLE`, then `config_overrides`, then `extra_args`.
    The environment is `environ` with `CODEX_HOME` the provider's home, any CODEX_HOME already in it replaced
    (whatever its case on Windows)."""
    flags = keyed.provider_flags(provider, settings, model or provider.model(settings, None), is_windows=is_windows)
    values = [*(flag for flag in flags if flag != "-c"), SUPPRESS_UNSTABLE, *config_overrides]
    argv = [*base, *ROUTE_ARGS, *(part for value in values for part in ("-c", value)), *extra_args]
    env = dict(environ)
    strip_env_var(env, "CODEX_HOME")
    env["CODEX_HOME"] = str(codex_home(settings, provider))
    return argv, env


def handed_env(environ: Mapping[str, str], key_env: str, bridge_env: Mapping[str, str] | None = None,
               state_dir: Path | None = None, cwd: str | None = None) -> dict[str, str]:
    """The environment of the bridge Codex starts for a thread: every AGENT_BRIDGE_* variable of `environ`, then
    `state_dir` as the state folder where `environ` names none (so the bridge and abc's watch of its jobs read one
    folder), then `bridge_env`. A blank state folder, in `environ` or `bridge_env`, names none: the bridge reads it
    as unset and would fall back to `~/.agent-bridge` (`config.state_dir_from_env`), so it never wins over a folder
    given. Last the two bridge-job markers (with them the bridge would refuse every run as nested), the key variable
    (it goes by `env_vars`, so its value is never written) and `keyed.NEVER_HANDED` are taken out, whichever of these
    gave them. Before `bridge_env`, `AGENT_BRIDGE_HOST_LIMIT_SECONDS` is set to the `tool_timeout_sec` Codex is
    given, whatever `environ` says: the bridge cannot see the provider's home's config, and would else read the limit
    of Codex's own home.

    With `cwd` (the session's folder), a relative state folder is made absolute against it, once, here: the bridge
    Codex starts would read it against the folder it runs in and abc's watch of its jobs against abc's own, and the
    two can differ."""
    env = {name: value for name, value in environ.items() if env_name_matches(name[:len(BRIDGE_PREFIX)], BRIDGE_PREFIX)
           and not _blank_state_dir(name, value)}
    if state_dir is not None and not any(env_name_matches(name, STATE_DIR_VAR) for name in env):
        env[STATE_DIR_VAR] = str(state_dir)
    strip_env_var(env, HOST_LIMIT_VAR)
    env[HOST_LIMIT_VAR] = str(WANTED_TIMEOUT_SECONDS)
    for name, value in (bridge_env or {}).items():
        if _blank_state_dir(name, value):
            continue
        strip_env_var(env, name)
        env[name] = value
    for name in (ENV_PARENT_JOB, ENV_PARENT_OWNER, key_env, *keyed.NEVER_HANDED):
        strip_env_var(env, name)
    if cwd is not None:
        for name, value in list(env.items()):
            if env_name_matches(name, STATE_DIR_VAR) and value.strip():
                folder = Path(value.strip()).expanduser()
                if not folder.is_absolute():
                    env[name] = str((Path(cwd) / folder).resolve())  # links followed; a missing one is fine
    return env


def _blank_state_dir(name: str, value: str) -> bool:
    return env_name_matches(name, STATE_DIR_VAR) and not value.strip()


def handed_state_dir(env: Mapping[str, str]) -> Path | None:
    """The state folder a handed environment (`handed_env`) names, read as the bridge reads it: stripped, `~`
    expanded. None when it names none."""
    value = next((value for name, value in env.items() if env_name_matches(name, STATE_DIR_VAR)), "").strip()
    return Path(value).expanduser() if value else None


def bridge_server_config(settings: Settings, *, command: Sequence[str], environ: Mapping[str, str],
                         bridge_env: Mapping[str, str] | None = None, cwd: str | None = None,
                         provider: KeyedProvider = NVIDIA) -> dict[str, Any]:
    """The `config` of every `thread/start` and `thread/resume` on the provider's route: the bridge's MCP server
    whole, since the provider's home sets none up, with the provider's key named in `env_vars` so the bridge runs that
    provider's jobs. `command` is the argv that starts the bridge; `cwd` is `handed_env`'s."""
    key_env = provider.key_env_in(settings)
    server: dict[str, Any] = {
        "command": command[0],
        "args": list(command[1:]),
        "env": handed_env(environ, key_env, bridge_env, settings.state_dir, cwd),
        "env_vars": [key_env],
        "tool_timeout_sec": WANTED_TIMEOUT_SECONDS,
        "tools": {name: {"approval_mode": "approve"} for name in BRIDGE_TOOLS},
    }
    return {"mcp_servers": {BRIDGE_SERVER: server}}


def endpoint_models(model: str | None, listed: Sequence[str], effort: str | None,
                    description: str = MODEL_DESCRIPTION) -> tuple[ModelChoice, ...]:
    """The configured model (none: left out), then the endpoint's others."""
    return (*((ModelChoice(id=model, label=model, description=description, efforts=EFFORTS, default_effort=effort),)
              if model else ()),
            *(ModelChoice(id=other, label=other, description=LISTED_DESCRIPTION, efforts=EFFORTS,
                          default_effort=effort) for other in listed if other != model))


def offered_models(provider: KeyedProvider, model: str, listed: Sequence[str], effort: str | None,
                   description: str = MODEL_DESCRIPTION) -> tuple[ModelChoice, ...]:
    """What the picker offers on the provider's route: `endpoint_models`, where `listed` holds only what the provider
    may run (`model_health.offered`). Of a guarded provider the configured model leads only when it is of the free
    kind and, once a list is read, in it: no other model is ever offered."""
    if provider.guarded and (not keyed.free_id(model) or (listed and model not in listed)):
        return endpoint_models(None, listed, effort, description)
    return endpoint_models(model, listed, effort, description)


def free_limits(counts: Mapping[str, int] | None, now: float | None = None) -> tuple[RateLimit, ...]:
    """Today's free requests (`keyed.free_requests`) as one window: the share used of the day's limit, ending at the
    next 00:00 UTC, and the counts themselves in its `status` (`FREE_COUNTS`), which the window shows beside the share.
    Empty when the key gives no limit."""
    limit = (counts or {}).get("limit")
    if not counts or not limit or limit <= 0:
        return ()
    used = counts["used"] if "used" in counts else limit - counts.get("remaining", limit)
    left = counts.get("remaining", limit - used)
    midnight = (int((time.time() if now is None else now) // 86400) + 1) * 86400  # UTC days have no leap seconds here
    ends = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(midnight))
    return (RateLimit(FREE_REQUESTS, used_percent=round(100.0 * max(0, used) / limit, 1), resets_at=ends,
                      status=FREE_COUNTS.format(used=used, limit=limit, left=left), label=FREE_LABEL),)


def refused_line(state_dir: Path, provider: str, model: str, state: str, at: float) -> str:
    """The line for a session on a model the provider refused: why, when that was found, and the best model known to
    work."""
    others = model_health.working(state_dir, provider, without=(model,))
    offer = OFFER.format(other=others[0]) if others else NO_OFFER.format(
        provider=model_health.LABELS.get(provider, provider))
    return MODEL_REFUSED.format(model=model, why=model_health.refused_words(provider, state),
                                when=time.strftime("%Y-%m-%d %H:%M", time.localtime(at)), offer=offer)


class NvidiaOrchestrator(CodexOrchestrator):
    """`Orchestrator` for a provider reached with a key over `codex app-server --stdio`, NVIDIA's by default. See the
    module docstring.

    `settings` are the bridge's settings (read with `Settings.from_env()` in `start()` when none are given).
    `provider` is the provider (`PROVIDER` when none is given; a test passes one at its own address).
    `bridge_command` is the argv of the bridge Codex starts for each thread (the bridge's own by default; a test
    passes another). `list_models` asks the endpoint for its models once the session is ready (see the docstring);
    off unless given, so nothing built without it reaches the network. Every other argument is the Codex route's,
    except that a `bridge_state_dir` given is replaced at the start by the state folder handed to that bridge."""

    name = "nvidia"
    PROVIDER: KeyedProvider = NVIDIA
    _no_key, _no_images, _no_fast, _model_description = NO_KEY, NO_IMAGES, NO_FAST, MODEL_DESCRIPTION
    _retry_without_config = False  # without the config the session would have no bridge (see the docstring)
    # NVIDIA's endpoint has no faster tier, whatever Codex's own model list says: `Capabilities.fast` and the `fast` of
    # `SessionReady` and `StateChanged` stay None (contract rule 17).
    _offers_fast = False

    def __init__(self, *, settings: Settings | None = None, provider: KeyedProvider | None = None,
                 bridge_command: Sequence[str] | None = None, list_models: bool = False, **codex: Any) -> None:
        super().__init__(**codex)
        self._provider = provider or self.PROVIDER
        self._list_models = list_models
        self._models_asked = False
        self._listed: tuple[str, ...] = ()  # the endpoint's models the provider may run, in its order
        self._keyed_settings = settings
        self._bridge_command = list(bridge_command) if bridge_command else None
        self._configured: str | None = None  # the model the settings name
        self._configured_effort: str | None = None
        self._handed: dict[str, Any] | None = None
        self._warned: set[tuple[int, str]] = set()  # (the switch count, the text) of each warning shown
        self._bridge_told = False  # the session opened last has had its line for a bridge that did not start
        self._health: dict[str, str] = {}  # the state this window last found of a model, kept or told (`_learn`)

    async def _before_launch(self, options: SessionOptions) -> str | None:
        """Once the Codex route has checked the mode, so a start with a mode that cannot be had makes nothing: the
        settings and the key (`_prepare`), the provider's locks (`_locks`), then the home and the bridge handed over
        (`_make_home`)."""
        problem = self._prepare(options)
        if problem is None:
            problem = await self._locks(options)
        return problem if problem is not None else self._make_home(options)

    def _key(self, options: SessionOptions) -> str | None:
        """The provider's key, looked for in the environment the child gets; read for each use and kept nowhere.
        Raises ValueError for a key variable's name that is not a name (the message never holds a value)."""
        assert self._keyed_settings is not None
        own = self._provider.key_env_in(self._keyed_settings)
        return keyed.lookup_key(self._provider, self._keyed_settings,
                                environ=child_env(self._base_env, options.env, own_key=own))

    def _prepare(self, options: SessionOptions) -> str | None:
        """Reads the settings, refuses an address that bills by use as the bridge's jobs are refused (`paid.refusal`),
        and checks the key: the line the start ends with, or None."""
        try:
            settings = self._keyed_settings or Settings.from_env()
        except Exception as exc:  # a setting the bridge cannot read
            return str(exc)
        self._keyed_settings = settings
        refused = paid.refusal(self._provider.name, settings)
        if refused is not None:
            return refused
        try:
            key = self._key(options)
        except ValueError as exc:  # a key variable name that is not a name; the message never holds a value
            return str(exc)
        if key is None:
            return self._no_key.format(name=self._provider.key_env_in(settings))
        self._configured = self._provider.model(settings, None)
        self._configured_effort = self._provider.effort(settings, None)
        return None

    async def _locks(self, options: SessionOptions) -> str | None:
        """What the provider checks before Codex starts: nothing on NVIDIA's (see `OpenRouterOrchestrator`)."""
        return None

    def _make_home(self, options: SessionOptions) -> str | None:
        """Makes the provider's home and the bridge handed over: the line the start ends with, or None."""
        assert self._keyed_settings is not None
        settings, provider = self._keyed_settings, self._provider
        home = codex_home(settings, provider)
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return f"abc could not make the {provider.label} Codex home {home}: {exc}"
        if self._bridge_command:
            command = list(self._bridge_command)
        else:
            from agent_bridge.install_cmd import default_command

            exe, args = default_command()
            command = [exe, *args]
        # A relative state folder is made absolute against the session's folder once, so the bridge and abc's watch
        # of its jobs read the same one.
        environ = child_env(self._base_env, options.env, own_key=provider.key_env_in(settings))
        self._handed = bridge_server_config(settings, command=command, environ=environ, bridge_env=self._bridge_env,
                                            cwd=options.cwd, provider=provider)
        folder = handed_state_dir(self._handed["mcp_servers"][BRIDGE_SERVER]["env"])
        if self._bridge_state_dir is not None and folder is not None:
            # abc reads the bridge's jobs where the bridge it hands Codex keeps them (see Bridge jobs in `codex.py`).
            self._bridge_state_dir = self._bridge.state_dir = folder
        return None

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        if attachments:
            raise Unsupported(self._no_images)
        await super().send(text, attachments)

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        if attachments:
            raise Unsupported(self._no_images)
        await super().steer(message_id, text, attachments)

    async def read_limits(self) -> None:
        """NVIDIA reports no limits (see Rate limits), so nothing is written (contract rule 15)."""
        raise Unsupported(NO_LIMITS)

    async def set_fast(self, on: bool) -> None:
        """The provider's endpoint has no faster tier, so nothing is written (contract rule 17)."""
        raise Unsupported(self._no_fast)

    # --- the Codex route's hooks ----------------------------------------------------------------

    def _configured_codex_bin(self) -> str | None:
        """`codex_bin` when given, else the settings' (`AGENT_BRIDGE_CODEX_BIN`), read at the start."""
        return self._codex_bin or (self._keyed_settings.codex_bin if self._keyed_settings is not None else None)

    def _launch(self, base: list[str], options: SessionOptions) -> tuple[list[str], dict[str, str]]:
        """The Codex route's launch less abc's tool server and big-results hook, which this route runs without
        (`docs/abc.md`), and with `NO_TOOL_SUGGEST` first among the `-c` values, as there. The environment holds
        the provider's own key and no other the sessions are not handed (`child_env`)."""
        assert self._keyed_settings is not None
        settings, provider = self._keyed_settings, self._provider
        environ = tools_launch.clean_env(tools_launch.absolute_state(
            child_env(self._base_env, options.env, own_key=provider.key_env_in(settings))))
        return launch(settings, base, environ=environ, provider=provider, model=options.model or self._configured,
                      config_overrides=(NO_TOOL_SUGGEST, *self._config_overrides, *self._own_agents(options),
                                        *((NO_OWN_SKILLS,) if options.skills is not None else ())),
                      extra_args=options.extra_args)

    def _own_agents(self, options: SessionOptions) -> tuple[str, ...]:
        """The `-c` value that turns Codex's own sub-agents off, as on the Codex route (`own_agents_off`)."""
        return own_agents_off(options)

    def _bridge_config(self) -> dict[str, Any]:
        assert self._handed is not None
        return copy.deepcopy(self._handed)

    def _no_bridge(self) -> dict[str, Any]:
        return {}  # the provider's home registers no bridge: leaving the handed server out is enough

    def _servers_off(self) -> bool:
        return False  # that home has none of the owner's servers, and no ChatGPT account

    def _ask_models(self) -> None:
        """`model/list` is written as on the Codex route, so the start-up is the one recorded, but not waited for:
        the list is OpenAI's and none of it is offered (`_offered_models`). Its reply, an error too, is let go."""
        self._model_list = {}
        assert self._peer is not None
        try:
            self._peer.request("model/list", {}, on_reply=lambda reply: None)
        except RpcClosed:
            pass  # the process is gone; `on_exit` reports it as a failed start

    def _offered_models(self, model_list: dict[str, Any]) -> tuple[ModelChoice, ...]:
        """The configured model, then the endpoint's own the provider may run (`_listed`, `offered_models`), with the
        same efforts, in the order and words of the record of which answer (`models_seen.by_health`)."""
        settings = self._keyed_settings
        model = self._configured or self._provider.model(settings, None)
        models = offered_models(self._provider, model, self._listed, self._configured_effort,
                                self._model_description)
        return models_seen.by_health(settings.state_dir, self.name, models) if settings is not None else models

    def _now_ready(self, history: Any = None) -> None:
        """The first `SessionReady`, with `MODEL_REFUSED` right after it when the record says the session's model is
        refused; then the endpoint's list is asked for."""
        if not self._ready and self._model and self._keyed_settings is not None:
            fact = model_health.states(self._keyed_settings.state_dir, self.name).get(self._model)
            if fact is not None and fact["state"] in (model_health.DOWN, model_health.NOT_ON_API):
                self._health[self._model] = fact["state"]
                self._after_ready.append(Notice(refused_line(self._keyed_settings.state_dir, self.name,
                                                             self._model, fact["state"], fact["at"])))
        super()._now_ready(history)
        if self._list_models and not self._models_asked:
            self._models_asked = True
            self._ask_endpoint_models()

    def _close_turn(self, status: str, *, error: str | None = None, **kwargs: Any) -> None:
        """A turn that completed keeps its model as working; one the provider refused as down or not on the API
        keeps it so, and says `MODEL_REFUSED`. Each once a window for a model, unless what is found of it changes;
        kept off the event loop (`_learn`)."""
        model, turn = self._model, self._turn_id
        super()._close_turn(status, error=error, **kwargs)
        if turn is None or not model or self._keyed_settings is None:
            return
        refused, held = model_health.verdict(error) if status == "failed" else None, self._health.get(model)
        if (refused is not None and held not in (model_health.DOWN, model_health.NOT_ON_API)) or (
                status == "completed" and held != model_health.WORKS):
            self._learn(model, refused)

    def _learn(self, model: str, refused: tuple[str, str] | None) -> None:
        """`model_health.note` on a thread of its own; the line for a refusal comes back on the event loop."""
        assert self._keyed_settings is not None
        state_dir, provider, loop = self._keyed_settings.state_dir, self.name, asyncio.get_running_loop()
        state, why = refused or (model_health.WORKS, "a turn in abc completed")
        self._health[model] = state

        def keep() -> None:
            now = time.time()
            model_health.note(state_dir, provider, model, state, why, now=now)
            if refused is None:
                return
            line = refused_line(state_dir, provider, model, state, now)
            with contextlib.suppress(RuntimeError):  # the loop is closed: the window is gone
                loop.call_soon_threadsafe(self._tell_refused, line)

        threading.Thread(target=keep, name=f"abc-{provider}-health", daemon=True).start()

    def _tell_refused(self, line: str) -> None:
        if not (self._ended or self._closing):
            self._emit(Notice(line))

    def _ask_endpoint_models(self) -> None:
        """One `GET <base_url>/models` on a thread of its own; its answer comes back on the event loop. The key is
        read for the call and goes only into the request."""
        settings, options = self._keyed_settings, self._options
        if settings is None or options is None:
            return
        try:
            key = self._key(options)
        except ValueError:
            return
        if key is None:
            return
        loop = asyncio.get_running_loop()
        provider = self._provider
        base_url = provider.base_url_in(settings)

        def ask() -> None:
            try:
                ids = model_health.offered(provider.name, model_health.fetch_models(base_url, key))
            except Exception:  # noqa: BLE001 - any failure keeps the list shown, and says nothing
                return
            try:
                loop.call_soon_threadsafe(self._endpoint_models, ids)
            except RuntimeError:
                pass  # the loop is closed: the window is gone

        threading.Thread(target=ask, name=f"abc-{provider.name}-models", daemon=True).start()

    def _endpoint_models(self, ids: list[str]) -> None:
        """The endpoint's models are known: a list that differs goes out in `SessionReady` again (contract rule 1),
        unless a session switch on its way carries it, or the session is ending."""
        if self._ended or self._closing or not ids:
            return
        self._listed = tuple(ids)
        models = self._offered_models({})
        if models == self._models:
            return
        self._models = models
        if self._ready and self._session_switch is None:
            self._send_ready()

    def _capabilities(self) -> Capabilities:
        return replace(super()._capabilities(), images=False)

    def _plan_prompt(self, peer: RpcPeer, plan: str, on_reply: Callable[[Reply], None]) -> None:
        """Writes nothing: `thread/prepareApprovedPlan` saves an item NVIDIA's server refuses, and every later turn
        of the session would fail (see the docstring). The prompt is the one Codex gives, so a reopened session
        reads the turn that carries it out as the approved plan's."""
        on_reply(Reply(result={"prompt": IMPLEMENT_PLAN}))

    # --- new sessions, warnings, the bridge's start ---------------------------------------------

    def _open_thread(self, method: str, extra: dict[str, Any], thread_id: str | None = None, *,
                     base: dict[str, Any] | None = None, **kwargs: Any) -> None:
        """A `thread/start` that names no model (a new session with none asked for) names the configured one:
        Codex would pick an OpenAI model. `thread/resume` gets none, so a session comes back with its own."""
        if method == "thread/start":
            assert self._options is not None
            base = dict(base) if base is not None else self._thread_params(model=self._options.model)
            base.setdefault("model", self._configured)
        super()._open_thread(method, extra, thread_id, base=base, **kwargs)

    def _on_thread_started(self, reply: Reply) -> None:
        """The start-up thread. A new one with no effort asked for takes the configured effort, which goes on its
        turns; a reopened one keeps its own."""
        if not self._resumed and not self._effort_asked and self._configured_effort:
            self._effort_asked = self._configured_effort
            self._effort_on_turns = True
        super()._on_thread_started(reply)

    def _dispatch(self, method: str, params: dict[str, Any]) -> None:
        if method == "warning":
            message = params.get("message")
            if isinstance(message, str) and message and self._turn_id is not None:
                shown = (self._generation, message)  # a session switched to starts afresh
                if shown in self._warned:
                    return
                self._warned.add(shown)
        super()._dispatch(method, params)

    def _on_mcp_status(self, params: dict[str, Any]) -> None:
        super()._on_mcp_status(params)
        if params.get("name") != BRIDGE_SERVER or params.get("status") != "failed" or self._bridge_told:
            return
        self._bridge_told = True
        notice = _failed_notice(params)
        if self._ready:
            self._emit(notice)
        else:
            self._after_ready.append(notice)  # right after the first SessionReady

    def _held_server_lines(self, lines: list[dict[str, Any]]) -> None:
        """A session switched to is opened here, so it gets its own line: once, from its own lines only, never from
        the old session's servers. One whose bridge failed while the switch was on its way has it right after its
        `SessionReady` and its history; a later failure of its thread has it as it comes (`_on_mcp_status`)."""
        self._bridge_told = False
        for params in lines:
            if params.get("name") == BRIDGE_SERVER and params.get("status") == "failed":
                self._bridge_told = True
                self._emit(_failed_notice(params))

    # --- sessions -------------------------------------------------------------------------------

    def _picker_params(self, cursor: str | None) -> dict[str, Any]:
        """The picker lists the bridge's own jobs too: Codex lists only interactive sessions unless told the
        kinds. `--continue` keeps the Codex route's list, so the jobs never fill its pages."""
        return {**super()._picker_params(cursor), "sourceKinds": list(SOURCE_KINDS)}

    def _open_refusal_line(self, method: str, thread_id: str | None, message: str, *, in_window: bool) -> str:
        """A session held by another writer may be a bridge job still running in it, so the line says so."""
        if method == "thread/resume" and HELD_ELSEWHERE in message:
            return (IN_USE if in_window else IN_USE_AT_START).format(id=thread_id)
        return super()._open_refusal_line(method, thread_id, message, in_window=in_window)


class OpenRouterOrchestrator(NvidiaOrchestrator):
    """OpenRouter's free models, behind the bridge's locks 2 and 3 (`keyed.guard`): checked before Codex starts and
    before each turn, switch or command, a pass counting for `keyed.PRICES_TTL` seconds. See the module docstring's
    last part."""

    name = "openrouter"
    PROVIDER = OPENROUTER
    _no_key, _no_images = OPENROUTER_NO_KEY, OPENROUTER_NO_IMAGES
    _no_fast, _model_description = OPENROUTER_NO_FAST, OPENROUTER_DESCRIPTION

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._cleared: dict[str, float] = {}  # each model that passed the locks, and when (`time.monotonic()`)

    async def _locks(self, options: SessionOptions) -> str | None:
        """The model the session opens on passes the locks before Codex starts: `--model`, else the configured one,
        as `thread/start` names it."""
        return await self._refusal(options.model or self._configured)

    async def _refusal(self, model: str | None) -> str | None:
        """The guard's line for `model`, or None when it passed less than `keyed.PRICES_TTL` seconds ago, as long as
        the price list is kept; with no model known, `OPENROUTER_NO_MODEL`. The key is read for the check and goes
        only into its requests; the check runs on a thread."""
        if not model:
            return OPENROUTER_NO_MODEL
        passed = self._cleared.get(model)
        if passed is not None and 0 <= time.monotonic() - passed < keyed.PRICES_TTL:
            return None
        assert self._keyed_settings is not None and self._options is not None
        provider = self._provider
        try:
            key = self._key(self._options)
        except ValueError as exc:
            return str(exc)
        if key is None:
            return self._no_key.format(name=provider.key_env_in(self._keyed_settings))
        asked = time.monotonic()
        refused = await asyncio.to_thread(keyed.guard, provider, provider.base_url_in(self._keyed_settings), key,
                                          model)
        if refused is not None:
            return refused[1]
        self._cleared[model] = asked
        return None

    async def _pass(self, model: str | None) -> None:
        """Raises `OrchestratorError` with the guard's line unless `model` passes the locks."""
        refused = await self._refusal(model)
        if refused is not None:
            raise OrchestratorError(refused)

    def _in_use(self) -> str | None:
        return self._wanted.get("model") or self._model

    async def set_model(self, model: str, effort: str | None = None) -> None:
        """A model whose pass has run out, or that has none, passes the locks before the switch is written."""
        self._require_switchable()
        await self._pass(model)
        await super().set_model(model, effort)

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        """Each turn's model passes the locks first, unless it passed a short while ago (`_refusal`); a session reopened
        on no model known sends nothing until one is picked."""
        if not attachments:
            self._can_send()
            await self._pass(self._in_use())
        await super().send(text, attachments)

    async def run_command(self, name: str, argument: str = "") -> None:
        """As `send`: a command of the route's may start a turn on the model in use."""
        self._require_switchable()
        await self._pass(self._in_use())
        await super().run_command(name, argument)

    def _own_agents(self, options: SessionOptions) -> tuple[str, ...]:
        """Codex's own sub-agents are off whatever the window asked, as in the bridge's jobs: one may name a model of
        its own, which no lock checks."""
        return (NO_OWN_AGENTS,)

    async def read_limits(self) -> None:
        """Today's free requests, read from the key on a thread (contract rule 15): one `UsageUpdated` with them as one
        window (`free_limits`), or one `CallFailed` when the key cannot be read or lock 2 refuses it."""
        self._require_running()
        if not self._ready:
            raise OrchestratorError(LIMITS_STARTING)
        if self._limits_read is not None:
            raise Busy(LIMITS_READING)
        assert self._keyed_settings is not None and self._options is not None
        provider, key = self._provider, self._key(self._options)
        if key is None:
            raise OrchestratorError(self._no_key.format(name=provider.key_env_in(self._keyed_settings)))
        base_url, loop, read = provider.base_url_in(self._keyed_settings), asyncio.get_running_loop(), object()

        def ask() -> None:
            try:
                data = keyed.read_key(base_url, key)
            except Exception as exc:  # noqa: BLE001 - the call's one outcome says it
                event: Any = CallFailed("read_limits", LIMITS_NOT_READ.format(why=keyed._failed(exc)))
            else:
                refused = keyed.key_refusal(provider, data)
                event = CallFailed("read_limits", refused) if refused else UsageUpdated(
                    limits=free_limits(keyed.free_requests(data)), answers="read_limits")
            with contextlib.suppress(RuntimeError):  # the loop is closed: the window is gone
                loop.call_soon_threadsafe(self._limits_outcome, read, event)

        self._limits_read = read
        self._limits_timer = loop.call_later(self._hold_seconds, lambda: self._limits_outcome(read, CallFailed(
            "read_limits", LIMITS_LATE.format(seconds=self._hold_seconds))))
        threading.Thread(target=ask, name="abc-openrouter-key", daemon=True).start()


def _failed_notice(params: dict[str, Any]) -> Notice:
    """The line for a bridge that did not start, with Codex's error."""
    error = params.get("error")
    return Notice(BRIDGE_FAILED.format(error=error if isinstance(error, str) and error else "no reason given"))

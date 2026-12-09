"""NVIDIA's hosted model as a chat orchestrator: the Codex route (`codex.py`) with a provider preset and a Codex
home of its own.

    abc --orchestrator nvidia

starts `codex app-server --stdio` as the Codex route does, with the bridge's own NVIDIA settings (`Settings` in
`config.py`, the helpers in `backends/nvidia.py`): the model, the effort, the API key's variable, the base URL and
the Codex home. Everything the Codex route does it does here, as its docstring says; only what differs is said
below. Sessions listed from the bridge's jobs, Codex's own sub-agents on NVIDIA and the docs come later.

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

What is built on it (`NvidiaOrchestrator`, a `CodexOrchestrator`):

- Settings. The constructor reads nothing, writes nothing and never raises (`cli.load_orchestrator` builds the
  object before anything is shown). It takes an optional `Settings` and the Codex route's own arguments; with
  none given, `Settings.from_env()` is read in `start()`, and a failure there ends the session `failed_to_start`
  with its message. The model is `resolve_nvidia_model(settings, None)`, the effort `default_nvidia_effort`.
- The key, before anything starts. The key variable is looked for in the environment the child would get (the
  `base_env` given, else this process's, with the session's env on top). None: the session ends
  `failed_to_start` with one line (`NO_KEY`) and no process is started. The key's value is never written in a
  line, a log or the argv: Codex reads it from its environment, by the name its `-c` flags give.
- The launch (`launch`). `CODEX_HOME` is the NVIDIA home, made in `start()` after the key check, any CODEX_HOME
  already in the environment replaced (whatever its case on Windows). The `-c` values are those of
  `nvidia_config_flags`, then `suppress_unstable_features_warning=true`, then the `config_overrides` given. No
  `mcp_servers` at launch.
- The bridge, handed over whole (`bridge_server_config`). Every `thread/start` and `thread/resume` carries the
  whole server: the bridge's own command (`install_cmd.default_command()`, unless one is passed), its `env`
  (every AGENT_BRIDGE_* variable of the child's environment but the two bridge-job markers, with which the
  bridge would refuse every run as nested, and the key variable should it be named so; then `bridge_env`), the
  key variable in `env_vars`, `tool_timeout_sec` 600 (`hosts.WANTED_TIMEOUT_SECONDS`) and every bridge tool
  approved. So the bridge Codex starts reads the settings abc read. A refused `thread/start` or `thread/resume`
  is never sent again without the config: the start ends with Codex's message, a switch in the window is
  refused.
- A bridge that does not start: when `agent-bridge` goes to `failed`, one `Notice` (`BRIDGE_FAILED`) with
  Codex's error, outside any turn; before the first `SessionReady` it comes right after it. Once per failure,
  never for another server. Only the session's own thread is read for it: a failure Codex reports for a session
  being switched to in the window is folded into the server list as on the Codex route.
- The model list is one model, the configured one, with the bridge's efforts (low, medium, high, xhigh) and the
  configured effort as its default; Codex's OpenAI list is not offered. A model it does not have is sent as asked
  and takes any effort, as on the Codex route.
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
  refused, gives the context meter only, as on the Codex route.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

from agent_bridge.backends.nvidia import (
    env_name_matches,
    lookup_nvidia_key,
    nvidia_config_flags,
    resolve_nvidia_model,
    strip_env_var,
)
from agent_bridge.chat.codex import (
    BRIDGE_SERVER,
    BRIDGE_TOOLS,
    ROUTE_ARGS,
    CodexOrchestrator,
    child_env,
)
from agent_bridge.chat.contract import (
    Capabilities,
    ImageAttachment,
    ModelChoice,
    Notice,
    OrchestratorError,
    SessionOptions,
    Unsupported,
)
from agent_bridge.chat.rpc import Reply
from agent_bridge.config import EffortLevel, Settings
from agent_bridge.hosts import WANTED_TIMEOUT_SECONDS
from agent_bridge.nesting import ENV_PARENT_JOB, ENV_PARENT_OWNER

NO_KEY = ("The NVIDIA route needs an API key in the environment variable {name}, and it is not set. Set it in the "
          "terminal that starts abc, then start abc again.")
BRIDGE_FAILED = "The bridge did not start, so its tools are missing from this session. Codex says: {error}"
NO_IMAGES = "NVIDIA's server takes no images, so this message cannot carry one. Send it without the image."

# Codex warns of its features still being built at every `thread/start` unless told not to.
SUPPRESS_UNSTABLE = "suppress_unstable_features_warning=true"
# The bridge's own efforts, the same for any NVIDIA model.
EFFORTS: tuple[str, ...] = get_args(EffortLevel)
BRIDGE_PREFIX = "AGENT_BRIDGE_"
MODEL_DESCRIPTION = "NVIDIA's hosted model, as the bridge's settings name it"


def codex_home(settings: Settings) -> Path:
    """The Codex home of the NVIDIA route, kept apart from Codex's own."""
    return Path(settings.nvidia_codex_home).expanduser()


def launch(settings: Settings, base: Sequence[str], *, environ: Mapping[str, str],
           config_overrides: Sequence[str] = (), extra_args: Sequence[str] = (),
           is_windows: bool | None = None) -> tuple[list[str], dict[str, str]]:
    """The argv and the environment Codex is started with on this route. Reads and writes nothing.

    The argv is `base`, the route's arguments, then as `-c` values those of `nvidia_config_flags`, then
    `SUPPRESS_UNSTABLE`, then `config_overrides`, then `extra_args`. The environment is `environ` with
    `CODEX_HOME` the NVIDIA home, any CODEX_HOME already in it replaced (whatever its case on Windows)."""
    flags = nvidia_config_flags(base_url=settings.nvidia_base_url, key_env=settings.nvidia_key_env,
                                is_windows=is_windows)
    values = [*(flag for flag in flags if flag != "-c"), SUPPRESS_UNSTABLE, *config_overrides]
    argv = [*base, *ROUTE_ARGS, *(part for value in values for part in ("-c", value)), *extra_args]
    env = dict(environ)
    strip_env_var(env, "CODEX_HOME")
    env["CODEX_HOME"] = str(codex_home(settings))
    return argv, env


def handed_env(environ: Mapping[str, str], key_env: str, bridge_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of the bridge Codex starts for a thread: every AGENT_BRIDGE_* variable of `environ` but the
    two bridge-job markers (with them the bridge would refuse every run as nested) and the key variable (it goes
    by `env_vars`, so its value is never written), then `bridge_env`."""
    markers = {ENV_PARENT_JOB, ENV_PARENT_OWNER}
    env: dict[str, str] = {}
    for name, value in environ.items():
        if not env_name_matches(name[:len(BRIDGE_PREFIX)], BRIDGE_PREFIX):
            continue
        if any(env_name_matches(name, marker) for marker in markers) or env_name_matches(name, key_env):
            continue
        env[name] = value
    if bridge_env:
        env.update(bridge_env)
    return env


def bridge_server_config(settings: Settings, *, command: Sequence[str], environ: Mapping[str, str],
                         bridge_env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The `config` of every `thread/start` and `thread/resume` on this route: the bridge's MCP server whole, since
    the NVIDIA home sets none up. `command` is the argv that starts the bridge."""
    server: dict[str, Any] = {
        "command": command[0],
        "args": list(command[1:]),
        "env": handed_env(environ, settings.nvidia_key_env, bridge_env),
        "env_vars": [settings.nvidia_key_env],
        "tool_timeout_sec": WANTED_TIMEOUT_SECONDS,
        "tools": {name: {"approval_mode": "approve"} for name in BRIDGE_TOOLS},
    }
    return {"mcp_servers": {BRIDGE_SERVER: server}}


class NvidiaOrchestrator(CodexOrchestrator):
    """`Orchestrator` for NVIDIA's hosted model over `codex app-server --stdio`. See the module docstring.

    `settings` are the bridge's settings (read with `Settings.from_env()` in `start()` when none are given).
    `bridge_command` is the argv of the bridge Codex starts for each thread (the bridge's own by default; a test
    passes another). Every other argument is the Codex route's."""

    name = "nvidia"
    _retry_without_config = False  # without the config the session would have no bridge (see the docstring)

    def __init__(self, *, settings: Settings | None = None, bridge_command: Sequence[str] | None = None,
                 **codex: Any) -> None:
        super().__init__(**codex)
        self._nvidia_settings = settings
        self._bridge_command = list(bridge_command) if bridge_command else None
        self._nvidia_model: str | None = None
        self._nvidia_effort: str | None = None
        self._handed: dict[str, Any] | None = None
        self._warned: set[tuple[int, str]] = set()  # (the switch count, the text) of each warning shown

    async def start(self, options: SessionOptions) -> None:
        if self._started:
            raise OrchestratorError("This session was already started.")
        problem = self._prepare(options)
        if problem is not None:
            self._started = True
            self._options = options
            self._end("failed_to_start", None, problem)
            return
        await super().start(options)

    def _prepare(self, options: SessionOptions) -> str | None:
        """Reads the settings, checks the key and makes the NVIDIA home: the line the start ends with, or None."""
        try:
            settings = self._nvidia_settings or Settings.from_env()
        except Exception as exc:  # a setting the bridge cannot read
            return str(exc)
        self._nvidia_settings = settings
        environ = child_env(self._base_env, options.env)
        try:
            key = lookup_nvidia_key(settings, environ=environ)
        except ValueError as exc:  # a key variable name that is not a name; the message never holds a value
            return str(exc)
        if key is None:
            return NO_KEY.format(name=settings.nvidia_key_env)
        home = codex_home(settings)
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return f"abc could not make the NVIDIA Codex home {home}: {exc}"
        if self._bridge_command:
            command = list(self._bridge_command)
        else:
            from agent_bridge.install_cmd import default_command

            exe, args = default_command()
            command = [exe, *args]
        self._handed = bridge_server_config(settings, command=command, environ=environ, bridge_env=self._bridge_env)
        self._nvidia_model = resolve_nvidia_model(settings, None)
        self._nvidia_effort = settings.default_nvidia_effort
        return None

    async def send(self, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        if attachments:
            raise Unsupported(NO_IMAGES)
        await super().send(text, attachments)

    async def steer(self, message_id: str, text: str, attachments: Sequence[ImageAttachment] = ()) -> None:
        if attachments:
            raise Unsupported(NO_IMAGES)
        await super().steer(message_id, text, attachments)

    # --- the Codex route's hooks ----------------------------------------------------------------

    def _launch(self, base: list[str], options: SessionOptions) -> tuple[list[str], dict[str, str]]:
        assert self._nvidia_settings is not None
        return launch(self._nvidia_settings, base, environ=child_env(self._base_env, options.env),
                      config_overrides=self._config_overrides, extra_args=options.extra_args)

    def _bridge_config(self) -> dict[str, Any]:
        assert self._handed is not None
        return copy.deepcopy(self._handed)

    def _offered_models(self, model_list: dict[str, Any]) -> tuple[ModelChoice, ...]:
        model = self._nvidia_model or resolve_nvidia_model(self._nvidia_settings, None)
        return (ModelChoice(id=model, label=model, description=MODEL_DESCRIPTION, efforts=EFFORTS,
                            default_effort=self._nvidia_effort),)

    def _capabilities(self) -> Capabilities:
        return replace(super()._capabilities(), images=False)

    # --- new sessions, warnings, the bridge's start ---------------------------------------------

    def _open_thread(self, method: str, extra: dict[str, Any], thread_id: str | None = None, *,
                     base: dict[str, Any] | None = None, **kwargs: Any) -> None:
        """A `thread/start` that names no model (a new session with none asked for) names the configured one:
        Codex would pick an OpenAI model. `thread/resume` gets none, so a session comes back with its own."""
        if method == "thread/start":
            assert self._options is not None
            base = dict(base) if base is not None else self._thread_params(model=self._options.model)
            base.setdefault("model", self._nvidia_model)
        super()._open_thread(method, extra, thread_id, base=base, **kwargs)

    def _on_thread_started(self, reply: Reply) -> None:
        """The start-up thread. A new one with no effort asked for takes the configured effort, which goes on its
        turns; a reopened one keeps its own."""
        if not self._resumed and not self._effort_asked and self._nvidia_effort:
            self._effort_asked = self._nvidia_effort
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
        name = params.get("name")
        was = self._mcp.get(name) if isinstance(name, str) else None
        super()._on_mcp_status(params)
        if name != BRIDGE_SERVER or params.get("status") != "failed" or was == "failed":
            return
        error = params.get("error")
        notice = Notice(BRIDGE_FAILED.format(error=error if isinstance(error, str) and error else "no reason given"))
        if self._ready:
            self._emit(notice)
        else:
            self._after_ready.append(notice)  # right after the first SessionReady

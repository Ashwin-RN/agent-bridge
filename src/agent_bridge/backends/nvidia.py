"""NVIDIA hosted Responses API backend (`nvidia`) via isolated Codex CLI (`codex`)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_bridge.backends.base import (
    BackendAdapter,
    BackendDefaults,
    Capabilities,
    CommandSpec,
    ParsedStream,
    QuotaPoolSpec,
    unhealthy_payload,
)
from agent_bridge.backends.codex import (
    _describe_codex_event,
    _redact_text,
    bridge_env_flags,
    build_codex_args,
    normalize_codex_usage,
    parse_codex_jsonl_events,
    resolve_codex_command,
    run_codex_turn,
)

if TYPE_CHECKING:
    from agent_bridge.config import EffortLevel, Settings
    from agent_bridge.models import JobStatus, ProviderState, RunRequest, RunResult
    from agent_bridge.runners import (
        OnActivityCallback,
        OnAttemptCallback,
        OnModelCallback,
        OnProviderStartCallback,
        OnSessionCallback,
    )

DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
DEFAULT_NVIDIA_EFFORT: EffortLevel = "high"
DEFAULT_NVIDIA_KEY_ENV = "NVIDIA_API_KEY"
DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"

NVIDIA_KEY_ENV_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_DEFAULT_MODEL_TOKENS: frozenset[str] = frozenset({"default", "auto", "latest", "inherit", "cli"})

NVIDIA_NO_READING_REASON = "rate-limited free tier (no quota read-out)"


def default_nvidia_codex_home() -> Path:
    """Default isolated `CODEX_HOME` directory for the `nvidia` backend."""
    return Path.home() / ".codex-nvidia"


def validate_nvidia_key_env(value: str) -> str:
    """Ensure `AGENT_BRIDGE_NVIDIA_KEY_ENV` is a valid variable name without ever echoing invalid values."""
    if not isinstance(value, str) or NVIDIA_KEY_ENV_RE.fullmatch(value) is None:
        raise ValueError(
            "Invalid AGENT_BRIDGE_NVIDIA_KEY_ENV: must be an environment variable name "
            "matching ^[A-Za-z_][A-Za-z0-9_]*$ (not an API key value)."
        )
    return value


def env_name_matches(candidate: str, target: str, *, case_insensitive: bool | None = None) -> bool:
    """Compare two environment variable names, case-insensitively on Windows."""
    ci = (os.name == "nt") if case_insensitive is None else case_insensitive
    return candidate.upper() == target.upper() if ci else candidate == target


def strip_env_var(
    env: dict[str, str],
    name: str,
    *,
    case_insensitive: bool | None = None,
) -> list[str]:
    """Remove every entry matching `name` from `env` (case-insensitively on Windows)."""
    removed = [key for key in list(env) if env_name_matches(key, name, case_insensitive=case_insensitive)]
    for key in removed:
        env.pop(key, None)
    return removed


def lookup_nvidia_key(
    settings: Settings,
    *,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Read the configured NVIDIA API key from the process environment only (never the registry)."""
    key_env = validate_nvidia_key_env(settings.nvidia_key_env)
    source = os.environ if environ is None else environ
    for k, v in source.items():
        if env_name_matches(k, key_env):
            cleaned = v.strip()
            return cleaned if cleaned else None
    return None


def has_nvidia_key(
    settings: Settings,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True if the configured NVIDIA key variable is present and non-empty."""
    return lookup_nvidia_key(settings, environ=environ) is not None


def _configured_key_env_from_environ() -> str:
    raw = os.environ.get("AGENT_BRIDGE_NVIDIA_KEY_ENV")
    if raw:
        try:
            return validate_nvidia_key_env(raw)
        except ValueError:
            return DEFAULT_NVIDIA_KEY_ENV
    return DEFAULT_NVIDIA_KEY_ENV


def nvidia_missing_key_error(key_env: str) -> str:
    return (
        f"NVIDIA API key is missing: environment variable {key_env} is not set. "
        "Set it in the host environment and restart the host."
    )


def nvidia_auth_guidance(key_env: str) -> str:
    return (
        f"NVIDIA authentication failed. Ensure environment variable {key_env} holds a valid "
        "NVIDIA API key in the host environment, restart the host if it was just set, and retry."
    )


# The names people and agents use for this backend's model; none is an id the endpoint knows, and sent as one it fails.
_FAMILY_NAMES = frozenset({"nemotron", "nvidia", "nim"})


def resolve_nvidia_model(settings: Settings | None, requested: str | None) -> str:
    """Always return a concrete NVIDIA model id; default/auto/latest/inherit/cli map to the NVIDIA default,
    and so does the family's name alone."""
    raw = (requested or "").strip()
    if not raw or raw.lower() in _DEFAULT_MODEL_TOKENS or raw.lower() in _FAMILY_NAMES:
        configured = (settings.default_nvidia_model if settings is not None else DEFAULT_NVIDIA_MODEL) or ""
        cleaned = configured.strip()
        return cleaned if cleaned and cleaned.lower() not in _DEFAULT_MODEL_TOKENS else DEFAULT_NVIDIA_MODEL
    return raw


def resolve_nvidia_effort(settings: Settings | None, requested: str | None) -> str | None:
    if requested and requested.strip():
        return requested.strip().lower()
    return settings.default_nvidia_effort if settings is not None else DEFAULT_NVIDIA_EFFORT


def nvidia_config_flags(
    *,
    base_url: str = DEFAULT_NVIDIA_BASE_URL,
    key_env: str = DEFAULT_NVIDIA_KEY_ENV,
    is_windows: bool | None = None,
) -> list[str]:
    """Build the `-c` provider, tool, sandbox, and shell-env flags for every NVIDIA Codex launch."""
    validated_key_env = validate_nvidia_key_env(key_env)
    win = (sys.platform == "win32") if is_windows is None else is_windows
    flags: list[str] = [
        "-c",
        'model_providers.nvidia.name="NVIDIA"',
        "-c",
        f"model_providers.nvidia.base_url={json.dumps(base_url)}",
        "-c",
        f"model_providers.nvidia.env_key={json.dumps(validated_key_env)}",
        "-c",
        'model_providers.nvidia.wire_api="responses"',
        "-c",
        'model_provider="nvidia"',
        "-c",
        'web_search="disabled"',
        "-c",
        "features.goals=false",  # NVIDIA refuses the rest of a chat once its model has called Codex's goal tool
    ]
    if win:
        # Prefer Windows 11's native MXC container sandbox and fall back to unelevated on
        # older Windows builds, avoiding elevated's shared local sandbox accounts (which
        # clash with ~/.codex across separate CODEX_HOME folders and re-trigger UAC prompts).
        flags.extend(
            [
                "-c",
                "features.prefer_mxc=true",
                "-c",
                'windows.sandbox="unelevated"',
            ]
        )
    flags.extend(["-c", f"shell_environment_policy.exclude={json.dumps([validated_key_env])}"])
    return flags


def build_nvidia_args(
    request: RunRequest,
    *,
    base: list[str],
    settings: Settings | None = None,
    effective_model: str | None = None,
    effective_effort: str | None = None,
    is_windows: bool | None = None,
) -> tuple[list[str], bool]:
    """Build Codex argv for `nvidia` on all launch forms (new run, resume, built-in review)."""
    model = resolve_nvidia_model(settings, effective_model)
    base_url = settings.nvidia_base_url if settings is not None else DEFAULT_NVIDIA_BASE_URL
    key_env = settings.nvidia_key_env if settings is not None else DEFAULT_NVIDIA_KEY_ENV
    flags = nvidia_config_flags(base_url=base_url, key_env=key_env, is_windows=is_windows)
    if settings is not None:
        # The NVIDIA home's own config may name the bridge's server too: hand it the state folder as Codex jobs do.
        flags.extend(bridge_env_flags(settings.codex_bridge_env, Path(settings.nvidia_codex_home).expanduser()))
    return build_codex_args(
        request,
        base=base,
        effective_model=model,
        effective_effort=effective_effort,
        extra_config_flags=flags,
        allow_fast=False,
    )


def build_nvidia_env(
    settings: Settings,
    request: RunRequest,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the isolated `nvidia` child environment with its own `CODEX_HOME` and key variable."""
    from agent_bridge.runners import job_env

    key_env = validate_nvidia_key_env(settings.nvidia_key_env)
    key_value = lookup_nvidia_key(settings, environ=environ)
    if key_value is None:
        raise RuntimeError(nvidia_missing_key_error(key_env))

    env = job_env(settings, request, cli="codex", allow_nvidia_key=True, base=environ)
    strip_env_var(env, key_env)
    env[key_env] = key_value

    codex_home = Path(settings.nvidia_codex_home).expanduser()
    codex_home.mkdir(parents=True, exist_ok=True)
    strip_env_var(env, "CODEX_HOME")
    env["CODEX_HOME"] = str(codex_home)
    return env


class NvidiaRunner:
    """Executes subagent turns against NVIDIA's hosted Responses API using an isolated Codex CLI."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def resolve_command(self) -> list[str]:
        return resolve_codex_command(self._settings.codex_bin)

    async def check_health(self) -> dict[str, Any]:
        from agent_bridge.runners import _check_cli_health, probe_env

        try:
            cmd = self.resolve_command()
        except Exception as exc:
            return {
                "command_found": False,
                "healthy": False,
                "available": False,
                "command": None,
                "version": None,
                "error": str(exc),
            }
        healthy, version, err = await _check_cli_health(cmd, env=probe_env(self._settings))
        return {
            "command_found": True,
            "healthy": healthy,
            "available": healthy,
            "command": cmd,
            "version": version,
            "error": err,
        }

    def build_args(
        self,
        request: RunRequest,
        *,
        effective_model: str | None,
        effective_effort: str | None,
    ) -> tuple[list[str], bool]:
        return build_nvidia_args(
            request,
            base=self.resolve_command(),
            settings=self._settings,
            effective_model=effective_model,
            effective_effort=effective_effort,
        )

    def build_env(self, request: RunRequest) -> dict[str, str]:
        return build_nvidia_env(self._settings, request)

    async def _run_once(
        self,
        request: RunRequest,
        *,
        effective_model: str,
        effective_effort: str | None,
        model_notice: str | None,
        deadline: float,
        on_session: OnSessionCallback | None,
        on_activity: OnActivityCallback | None,
        on_model: OnModelCallback | None,
        on_provider_start: OnProviderStartCallback | None = None,
    ) -> RunResult:
        from agent_bridge.models import RunResult

        model = resolve_nvidia_model(self._settings, effective_model)
        key_env = validate_nvidia_key_env(self._settings.nvidia_key_env)
        key_value = lookup_nvidia_key(self._settings)
        if key_value is None:
            if on_model:
                on_model(model, "requested")
            return RunResult(
                status="failed",
                session_id=request.session_id,
                model=model,
                effort=effective_effort,
                model_notice=model_notice,
                effective_cwd=request.cwd,
                worktree_path=request.worktree_path,
                worktree_branch=request.worktree_branch,
                worktree_commit=request.worktree_commit,
                duration_seconds=0.0,
                usage_status="missing",
                error=nvidia_missing_key_error(key_env),
                failure_reason="auth_error",
                provider_state="stopped",
                retry_guidance=nvidia_auth_guidance(key_env),
                provider_invoked=False,
            )

        def _post_classify(
            status: JobStatus,
            reason: str,
            pstate: ProviderState,
            guidance: str,
        ) -> tuple[JobStatus, str, ProviderState, str]:
            if reason == "auth_error":
                return status, reason, pstate, nvidia_auth_guidance(key_env)
            return status, reason, pstate, guidance

        return await run_codex_turn(
            request,
            settings=self._settings,
            backend="nvidia",
            cli_label="NVIDIA",
            build_args=lambda req, m, e: self.build_args(req, effective_model=m, effective_effort=e),
            build_env=self.build_env,
            effective_model=model,
            effective_effort=effective_effort,
            reported_model=model,
            reported_effort=effective_effort,
            model_notice=model_notice,
            deadline=deadline,
            on_session=on_session,
            on_activity=on_activity,
            on_model=on_model,
            on_provider_start=on_provider_start,
            redact_values=(key_value,),
            env_before_provider_start=True,
            post_classify=_post_classify,
        )

    async def run(
        self,
        request: RunRequest,
        *,
        deadline: float | None = None,
        prior_watermark: dict[str, Any] | None = None,
        on_session: OnSessionCallback | None = None,
        on_activity: OnActivityCallback | None = None,
        on_model: OnModelCallback | None = None,
        on_provider_start: OnProviderStartCallback | None = None,
        on_attempt: OnAttemptCallback | None = None,
    ) -> RunResult:
        import asyncio

        from agent_bridge import runners

        _ = prior_watermark  # Codex JSONL reports exact per-turn usage natively.
        overall_deadline = deadline if deadline is not None else (time.monotonic() + request.timeout_seconds)
        effective_model = resolve_nvidia_model(self._settings, request.model)
        effective_effort = resolve_nvidia_effort(self._settings, request.effort)

        result = await self._run_once(
            request,
            effective_model=effective_model,
            effective_effort=effective_effort,
            model_notice=None,
            deadline=overall_deadline,
            on_session=on_session,
            on_activity=on_activity,
            on_model=on_model,
            on_provider_start=on_provider_start,
        )

        # Never retry model_unavailable by dropping -m: NVIDIA always requires an explicit model.
        # Keep one bounded retry for transient service errors on NEW read-only tasks only.
        if (
            request.mode == "read_only"
            and result.status == "failed"
            and result.failure_reason == "transient_service"
            and runners._can_auto_retry_attempt(request, result, kind="transient")
            and (overall_deadline - time.monotonic()) > runners.TRANSIENT_RETRY_MIN_REMAINING_SECONDS
        ):
            await runners._maybe_await(on_attempt, runners._make_attempt_summary(1, result, backend="nvidia"))
            if on_activity:
                on_activity("transient service error; retrying once")
            await asyncio.sleep(runners.TRANSIENT_RETRY_BACKOFF_SECONDS)
            second = await self._run_once(
                request,
                effective_model=effective_model,
                effective_effort=effective_effort,
                model_notice=None,
                deadline=overall_deadline,
                on_session=on_session,
                on_activity=on_activity,
                on_model=on_model,
                on_provider_start=on_provider_start,
            )
            return runners._merge_retry_results(result, second, backend="nvidia")

        return result


class NvidiaAdapter(BackendAdapter):
    """Adapter for NVIDIA's hosted models via an isolated Codex CLI (`codex`)."""

    name = "nvidia"
    cli_name = "codex"
    aliases = ("nemotron", "nim")
    dashboard_order = 40
    advisory_order = 40
    default_model_placeholder = "nvidia-default"
    missing_terminal_event_name = "turn.completed"
    capabilities = Capabilities(
        resume=True,
        worktree=True,
        builtin_review=True,
        model_catalog=False,
        fast_tier=False,
        extra_dirs=True,
        extra_dirs_on_resume=False,
        reports_observed_model=False,
        model_encodes_effort=False,
        cumulative_session_usage=False,
        tracks_native_subagents=False,
        strict_session_ownership=True,
    )
    quota_pools = (
        QuotaPoolSpec(
            pool="nvidia",
            backend="nvidia",
            label="NVIDIA",
            dashboard_label="NVIDIA free tier",
            no_reading_reason=NVIDIA_NO_READING_REASON,
            quota_view_no_reading=NVIDIA_NO_READING_REASON,
            advisory_models_fallback=(f"{DEFAULT_NVIDIA_MODEL} ({DEFAULT_NVIDIA_EFFORT})",),
            quota_display_order=50,
        ),
    )

    @property
    def default_model_label(self) -> str:
        return "NVIDIA's default model"

    def defaults(self, settings: Settings) -> BackendDefaults:
        return BackendDefaults(
            model=settings.default_nvidia_model,
            effort=settings.default_nvidia_effort,
            timeout_seconds=settings.default_timeout_seconds,
        )

    def resolve_model_and_effort(
        self,
        settings: Settings,
        requested_model: str | None,
        requested_effort: str | None,
    ) -> tuple[str | None, str | None]:
        return resolve_nvidia_model(settings, requested_model), resolve_nvidia_effort(settings, requested_effort)

    def extra_dirs_on_resume_error(self) -> str:
        return (
            "extra_dirs is not supported when resuming an nvidia session "
            "(`codex exec resume` does not accept --add-dir). Start a new nvidia session instead."
        )

    def resolve_command(self, settings: Settings) -> list[str]:
        return resolve_codex_command(settings.codex_bin)

    def build_command(
        self,
        request: RunRequest,
        *,
        cmd: list[str],
        model: str | None = None,
        effort: str | None = None,
        **kwargs: Any,
    ) -> CommandSpec:
        settings: Settings | None = kwargs.get("settings")
        is_windows: bool | None = kwargs.get("is_windows")
        argv, use_stdin = build_nvidia_args(
            request,
            base=cmd,
            settings=settings,
            effective_model=model,
            effective_effort=effort,
            is_windows=is_windows,
        )
        return CommandSpec(argv=argv, stdin_text=request.prompt if use_stdin else None)

    def build_env(self, settings: Settings, request: RunRequest) -> dict[str, str]:
        return build_nvidia_env(settings, request)

    def parse_stream(
        self,
        lines: list[str],
        *,
        request: RunRequest | None = None,
    ) -> ParsedStream:
        parsed = parse_codex_jsonl_events(lines, backend="nvidia")
        response = parsed["response"]
        builtin_review = bool(
            request is not None
            and request.review_scope is not None
            and not request.prompt.strip()
            and response
        )
        return ParsedStream(
            session_id=parsed["session_id"],
            model=None,
            response=response,
            usage=parsed["usage"],
            terminal_event_seen=bool(parsed["turn_completed"] or builtin_review),
            is_error=bool(parsed["errors"]),
            errors=tuple(parsed["errors"]),
        )

    def describe_event(self, event: dict[str, Any]) -> str | None:
        return _describe_codex_event(event)

    def stream_log_redactor(self, settings: Settings) -> Callable[[str], str] | None:
        # The same redaction `run_codex_turn` applies to replies, errors and stderr for this backend.
        key_value = lookup_nvidia_key(settings)
        if not key_value:
            return None
        secrets = (key_value,)
        return lambda text: _redact_text(text, secrets)

    def normalize_usage(
        self,
        raw_usage: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        return normalize_codex_usage(raw_usage, provider="nvidia")

    async def probe_backend(
        self,
        runner: Any,
        settings: Settings,
        *,
        refresh_models: bool = False,
    ) -> dict[str, Any]:
        _ = refresh_models
        try:
            health = await runner.check_health()
        except Exception as exc:
            health = unhealthy_payload(exc)
        key_present = has_nvidia_key(settings)
        available = bool(health.get("available")) and key_present
        error = health.get("error")
        if health.get("healthy") and not key_present and not error:
            error = nvidia_missing_key_error(settings.nvidia_key_env)
        return {
            "backend": "nvidia",
            "cli": "codex",
            "quota_pool": "nvidia",
            "default_model": settings.default_nvidia_model,
            "default_effort": settings.default_nvidia_effort,
            "key_env": settings.nvidia_key_env,
            "key_present": key_present,
            **health,
            "available": available,
            "error": error,
        }

    def classify_failure(
        self,
        *,
        exit_code: int | None,
        error_text: str | None,
        stderr_text: str | None,
        timed_out_locally: bool = False,
        process_stopped: bool = True,
    ) -> tuple[JobStatus, str, ProviderState, str] | None:
        from agent_bridge.runners import _AUTH_PATTERNS, _QUOTA_PATTERNS

        _ = exit_code
        if timed_out_locally:
            return None
        combined = f"{error_text or ''}\n{stderr_text or ''}"
        local_state: ProviderState = "stopped" if process_stopped else "possibly_running"
        if any(p.search(combined) for p in _AUTH_PATTERNS):
            return ("failed", "auth_error", local_state, nvidia_auth_guidance(_configured_key_env_from_environ()))
        if any(p.search(combined) for p in _QUOTA_PATTERNS):
            return (
                "failed",
                "quota_exceeded",
                local_state,
                "NVIDIA's rate-limited free tier rejected the request (429 / rate limit). "
                "Wait briefly or delegate to another backend.",
            )
        return None

    def create_runner(self, settings: Settings) -> NvidiaRunner:
        return NvidiaRunner(settings)

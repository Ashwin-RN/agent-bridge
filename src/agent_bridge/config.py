"""Configuration, backend/mode/effort normalization, and quota pool classification."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from agent_bridge.backends.claude import (
    CLAUDE_MODEL_ALIASES,
    DEFAULT_CLAUDE_EFFORT,
    DEFAULT_CLAUDE_MODEL,
    split_claude_model_and_effort,
)
from agent_bridge.backends.codex import (
    DEFAULT_CODEX_EFFORT,
    DEFAULT_CODEX_MODEL,
    read_codex_local_defaults,
)
from agent_bridge.backends.nvidia import (
    DEFAULT_NVIDIA_BASE_URL,
    DEFAULT_NVIDIA_EFFORT,
    DEFAULT_NVIDIA_KEY_ENV,
    DEFAULT_NVIDIA_MODEL,
    default_nvidia_codex_home,
    validate_nvidia_key_env,
)
from agent_bridge.backends.keyed import OPENROUTER
from agent_bridge.backends.registry import get_default_registry

BackendName = str
QuotaPool = str
ExecutionMode = Literal["read_only", "edit"]
EffortLevel = Literal["low", "medium", "high", "xhigh"]

_INHERIT_TOKENS: frozenset[str] = frozenset({"auto", "latest", "default", "inherit", "cli"})

MODE_ALIASES: dict[str, ExecutionMode] = {
    "read_only": "read_only",
    "readonly": "read_only",
    "read-only": "read_only",
    "plan": "read_only",
    "edit": "edit",
    "write": "edit",
    "workspace_write": "edit",
    "workspace-write": "edit",
    "auto": "edit",
}

EFFORT_ALIASES: dict[str, EffortLevel] = {
    "low": "low",
    "lo": "low",
    "medium": "medium",
    "med": "medium",
    "high": "high",
    "hi": "high",
    "xhigh": "xhigh",
    "xh": "xhigh",
    "extra-high": "xhigh",
    "extrahigh": "xhigh",
    "max": "xhigh",
}

MIN_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 3600


def normalize_backend(value: str) -> BackendName:
    return get_default_registry().normalize_backend(value)


def resolve_backend_and_model_hint(
    backend: str,
    model: str | None,
) -> tuple[BackendName, str | None]:
    """Normalize backend while turning pool shortcuts (`agy-claude`, `agy-opus`, `agy-gpt`) into model defaults."""
    return get_default_registry().resolve_backend_and_model_hint(backend, model)


def classify_quota_pool(backend: str, model: str | None = None) -> QuotaPool:
    """Map `(backend, model)` onto its subscription quota pool via the backend adapter."""
    return get_default_registry().classify_quota_pool(backend, model)


def normalize_mode(value: str | None) -> ExecutionMode:
    if value is None or not value.strip():
        return "read_only"
    key = value.strip().lower()
    if key not in MODE_ALIASES:
        raise ValueError(
            f"Unknown mode {value!r}. Expected 'read_only' or 'edit'."
        )
    return MODE_ALIASES[key]


def normalize_effort(value: str | None) -> EffortLevel | None:
    if value is None or not value.strip():
        return None
    key = value.strip().lower()
    if key not in EFFORT_ALIASES:
        raise ValueError(
            f"Unknown effort {value!r}. Expected one of: low, medium, high, xhigh."
        )
    return EFFORT_ALIASES[key]


STATE_DB_FILENAME = "bridge.db"


def state_dir_from_env() -> Path:
    """The bridge's state folder: `AGENT_BRIDGE_STATE_DIR` if set, else `~/.agent-bridge`.

    The one rule for every reader of the state folder (the server and `agent-bridge status`).
    It reads no other variable and never raises on a value it does not recognise.
    """
    raw = os.environ.get("AGENT_BRIDGE_STATE_DIR", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".agent-bridge"


def clamp_timeout(timeout_seconds: int | None, default: int) -> int:
    value = default if timeout_seconds is None else int(timeout_seconds)
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


@dataclass(frozen=True)
class Settings:
    default_neon_model: str
    default_codex_model: str | None
    default_codex_effort: EffortLevel | None
    default_timeout_seconds: int
    max_concurrent_jobs: int
    max_stored_jobs: int
    models_cache_ttl_seconds: float
    quota_cache_ttl_seconds: float
    owner_stale_seconds: float
    state_dir: Path
    agy_bin: str | None
    codex_bin: str | None
    default_cwd: Path
    default_claude_model: str | None = DEFAULT_CLAUDE_MODEL
    default_claude_effort: EffortLevel | None = DEFAULT_CLAUDE_EFFORT
    claude_bin: str | None = None
    # "plan": leave API credentials out of a Claude job's environment, so it runs on the signed-in plan.
    # "inherit": pass the environment on as it is.
    claude_auth: str = "plan"
    # "trim": leave variables whose names look like credentials out of a job's environment.
    # "inherit": pass the environment on as it is.
    child_env: str = "trim"
    # Exact variable names exempted from trimming, using Windows' uppercase environment keys there.
    child_env_keep: frozenset[str] = frozenset()
    # "on": the bridge reads the plans' model lists and the public scores again, once a day (`facts.py`). "off": never.
    refresh: str = "on"
    default_nvidia_model: str = DEFAULT_NVIDIA_MODEL
    default_nvidia_effort: EffortLevel | None = DEFAULT_NVIDIA_EFFORT
    nvidia_key_env: str = DEFAULT_NVIDIA_KEY_ENV
    nvidia_base_url: str = DEFAULT_NVIDIA_BASE_URL
    nvidia_codex_home: Path = field(default_factory=default_nvidia_codex_home)
    # OpenRouter's free models (`backends/keyed.py`): its address and key variable are fixed, not settings.
    default_openrouter_model: str = OPENROUTER.default_model
    default_openrouter_effort: EffortLevel | None = OPENROUTER.default_effort
    openrouter_codex_home: Path = field(default_factory=lambda: Path.home() / OPENROUTER.codex_home)
    # What a Codex job hands the bridge server Codex starts (`backends.codex.bridge_env_flags`): set by `from_env`
    # only when the bridge was given a state folder (`AGENT_BRIDGE_STATE_DIR`), else empty and nothing is handed.
    codex_bridge_env: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        validate_nvidia_key_env(self.nvidia_key_env)

    @classmethod
    def from_env(cls) -> Settings:
        default_neon_model = (
            os.environ.get("AGENT_BRIDGE_NEON_MODEL", "neon-high").strip() or "neon-high"
        )

        raw_codex_model = os.environ.get("AGENT_BRIDGE_CODEX_MODEL")
        if raw_codex_model is None or not raw_codex_model.strip():
            default_codex_model: str | None = DEFAULT_CODEX_MODEL
        elif raw_codex_model.strip().lower() in {"auto", "latest", "default", "inherit", "cli"}:
            default_codex_model = None
        else:
            default_codex_model = raw_codex_model.strip()

        raw_codex_effort = os.environ.get("AGENT_BRIDGE_CODEX_EFFORT")
        if raw_codex_effort is None or not raw_codex_effort.strip():
            default_codex_effort: EffortLevel | None = DEFAULT_CODEX_EFFORT
        elif raw_codex_effort.strip().lower() in {"inherit", "cli", "default", "auto"}:
            default_codex_effort = None
        else:
            default_codex_effort = normalize_effort(raw_codex_effort)

        raw_claude_model = os.environ.get("AGENT_BRIDGE_CLAUDE_MODEL")
        if raw_claude_model is None or not raw_claude_model.strip():
            default_claude_model: str | None = DEFAULT_CLAUDE_MODEL
        elif raw_claude_model.strip().lower() in _INHERIT_TOKENS:
            default_claude_model = None
        else:
            default_claude_model = raw_claude_model.strip()

        raw_claude_effort = os.environ.get("AGENT_BRIDGE_CLAUDE_EFFORT")
        if raw_claude_effort is None or not raw_claude_effort.strip():
            default_claude_effort: EffortLevel | None = DEFAULT_CLAUDE_EFFORT
        elif raw_claude_effort.strip().lower() in _INHERIT_TOKENS:
            default_claude_effort = None
        else:
            default_claude_effort = normalize_effort(raw_claude_effort)

        raw_nvidia_model = os.environ.get("AGENT_BRIDGE_NVIDIA_MODEL")
        if (
            raw_nvidia_model is None
            or not raw_nvidia_model.strip()
            or raw_nvidia_model.strip().lower() in _INHERIT_TOKENS
        ):
            default_nvidia_model = DEFAULT_NVIDIA_MODEL
        else:
            default_nvidia_model = raw_nvidia_model.strip()

        raw_nvidia_effort = os.environ.get("AGENT_BRIDGE_NVIDIA_EFFORT")
        if raw_nvidia_effort is None or not raw_nvidia_effort.strip():
            default_nvidia_effort: EffortLevel | None = DEFAULT_NVIDIA_EFFORT
        elif raw_nvidia_effort.strip().lower() in _INHERIT_TOKENS:
            default_nvidia_effort = None
        else:
            default_nvidia_effort = normalize_effort(raw_nvidia_effort)

        raw_nvidia_key_env = os.environ.get("AGENT_BRIDGE_NVIDIA_KEY_ENV")
        if raw_nvidia_key_env is None or raw_nvidia_key_env == "":
            nvidia_key_env = DEFAULT_NVIDIA_KEY_ENV
        else:
            nvidia_key_env = validate_nvidia_key_env(raw_nvidia_key_env)

        nvidia_base_url = (
            os.environ.get("AGENT_BRIDGE_NVIDIA_BASE_URL", "").strip() or DEFAULT_NVIDIA_BASE_URL
        )
        raw_nvidia_codex_home = os.environ.get("AGENT_BRIDGE_NVIDIA_CODEX_HOME", "").strip()
        nvidia_codex_home = (
            Path(raw_nvidia_codex_home).expanduser()
            if raw_nvidia_codex_home
            else default_nvidia_codex_home()
        )

        raw_openrouter_model = os.environ.get("AGENT_BRIDGE_OPENROUTER_MODEL", "").strip()
        default_openrouter_model = (
            raw_openrouter_model
            if raw_openrouter_model and raw_openrouter_model.lower() not in _INHERIT_TOKENS
            else OPENROUTER.default_model
        )
        raw_openrouter_effort = os.environ.get("AGENT_BRIDGE_OPENROUTER_EFFORT", "").strip()
        default_openrouter_effort = (
            normalize_effort(raw_openrouter_effort)
            if raw_openrouter_effort and raw_openrouter_effort.lower() not in _INHERIT_TOKENS
            else OPENROUTER.default_effort
        )
        raw_openrouter_codex_home = os.environ.get("AGENT_BRIDGE_OPENROUTER_CODEX_HOME", "").strip()
        openrouter_codex_home = (
            Path(raw_openrouter_codex_home).expanduser()
            if raw_openrouter_codex_home
            else Path.home() / OPENROUTER.codex_home
        )

        raw_claude_auth = os.environ.get("AGENT_BRIDGE_CLAUDE_AUTH", "").strip().lower() or "plan"
        if raw_claude_auth not in {"plan", "inherit"}:
            raise ValueError(
                f"Unknown AGENT_BRIDGE_CLAUDE_AUTH {raw_claude_auth!r}. Expected 'plan' or 'inherit'."
            )

        raw_child_env = os.environ.get("AGENT_BRIDGE_CHILD_ENV", "").strip().lower() or "trim"
        if raw_child_env not in {"trim", "inherit"}:
            raise ValueError(
                f"Unknown AGENT_BRIDGE_CHILD_ENV {raw_child_env!r}. Expected 'trim' or 'inherit'."
            )
        raw_refresh = os.environ.get("AGENT_BRIDGE_REFRESH", "").strip().lower() or "on"
        if raw_refresh not in {"on", "off"}:
            raise ValueError(f"Unknown AGENT_BRIDGE_REFRESH {raw_refresh!r}. Expected 'on' or 'off'.")
        child_env_keep = frozenset(
            name.upper() if os.name == "nt" else name
            for part in os.environ.get("AGENT_BRIDGE_CHILD_ENV_KEEP", "").split(",")
            if (name := part.strip())
        )

        default_timeout = int(os.environ.get("AGENT_BRIDGE_DEFAULT_TIMEOUT", "300"))
        max_concurrent = max(1, int(os.environ.get("AGENT_BRIDGE_MAX_CONCURRENT", "8")))
        max_stored = max(20, int(os.environ.get("AGENT_BRIDGE_MAX_STORED_JOBS", "500")))
        models_ttl = float(os.environ.get("AGENT_BRIDGE_MODELS_TTL_SECONDS", "900"))
        quota_ttl = float(os.environ.get("AGENT_BRIDGE_QUOTA_TTL_SECONDS", "120"))
        owner_stale = float(os.environ.get("AGENT_BRIDGE_OWNER_STALE_SECONDS", "30"))
        state_dir = state_dir_from_env()
        agy_bin = os.environ.get("AGENT_BRIDGE_AGY_BIN", "").strip() or None
        codex_bin = os.environ.get("AGENT_BRIDGE_CODEX_BIN", "").strip() or None
        claude_bin = os.environ.get("AGENT_BRIDGE_CLAUDE_BIN", "").strip() or None
        default_cwd_raw = os.environ.get("AGENT_BRIDGE_DEFAULT_CWD", "").strip()
        default_cwd = (
            Path(default_cwd_raw).expanduser().resolve()
            if default_cwd_raw
            else Path.cwd().resolve()
        )

        return cls(
            default_neon_model=default_neon_model,
            default_codex_model=default_codex_model,
            default_codex_effort=default_codex_effort,
            default_timeout_seconds=clamp_timeout(default_timeout, 300),
            max_concurrent_jobs=max_concurrent,
            max_stored_jobs=max_stored,
            models_cache_ttl_seconds=max(30.0, models_ttl),
            quota_cache_ttl_seconds=max(10.0, quota_ttl),
            owner_stale_seconds=max(5.0, owner_stale),
            state_dir=state_dir,
            agy_bin=agy_bin,
            codex_bin=codex_bin,
            default_cwd=default_cwd,
            default_claude_model=default_claude_model,
            default_claude_effort=default_claude_effort,
            claude_bin=claude_bin,
            claude_auth=raw_claude_auth,
            child_env=raw_child_env,
            child_env_keep=child_env_keep,
            default_nvidia_model=default_nvidia_model,
            default_nvidia_effort=default_nvidia_effort,
            nvidia_key_env=nvidia_key_env,
            nvidia_base_url=nvidia_base_url,
            nvidia_codex_home=nvidia_codex_home,
            default_openrouter_model=default_openrouter_model,
            default_openrouter_effort=default_openrouter_effort,
            openrouter_codex_home=openrouter_codex_home,
            codex_bridge_env=handed_to_codex_bridge(os.environ, state_dir),
            refresh=raw_refresh,
        )


def handed_to_codex_bridge(environ: Mapping[str, str], state_dir: Path) -> tuple[tuple[str, str], ...]:
    """What the bridge hands the bridge server a Codex job starts: as abc does for its own Codex sessions
    (`cli_start.codex_bridge_env`), the state folder when one was given, and the CLI paths named beside it; nothing
    when none was given. The folder goes as the absolute path this bridge uses, since that server starts elsewhere."""
    if not (environ.get("AGENT_BRIDGE_STATE_DIR") or "").strip():
        return ()
    from agent_bridge.cli_start import codex_bridge_env

    handed = codex_bridge_env(environ)
    if not handed:
        return ()
    handed["AGENT_BRIDGE_STATE_DIR"] = os.path.abspath(state_dir)
    return tuple(handed.items())


__all__ = [
    "BackendName",
    "CLAUDE_MODEL_ALIASES",
    "DEFAULT_CLAUDE_EFFORT",
    "DEFAULT_CLAUDE_MODEL",
    "DEFAULT_CODEX_EFFORT",
    "DEFAULT_CODEX_MODEL",
    "DEFAULT_NVIDIA_BASE_URL",
    "DEFAULT_NVIDIA_EFFORT",
    "DEFAULT_NVIDIA_KEY_ENV",
    "DEFAULT_NVIDIA_MODEL",
    "EFFORT_ALIASES",
    "EffortLevel",
    "ExecutionMode",
    "MAX_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "MODE_ALIASES",
    "QuotaPool",
    "STATE_DB_FILENAME",
    "Settings",
    "clamp_timeout",
    "classify_quota_pool",
    "normalize_backend",
    "normalize_effort",
    "normalize_mode",
    "read_codex_local_defaults",
    "resolve_backend_and_model_hint",
    "split_claude_model_and_effort",
    "state_dir_from_env",
]

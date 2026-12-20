"""NVIDIA's hosted Responses API backend (`nvidia`), one of the providers reached with a key (`keyed.py`): its names
as the rest of the bridge and abc use them."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.backends import keyed
from agent_bridge.backends.keyed import (
    FALLBACK_MIN_REMAINING_SECONDS,
    NVIDIA,
    KeyedAdapter,
    KeyedRunner,
    env_name_matches,
    strip_env_var,
)

if TYPE_CHECKING:
    from agent_bridge.config import EffortLevel, Settings
    from agent_bridge.models import RunRequest

DEFAULT_NVIDIA_MODEL = NVIDIA.default_model
DEFAULT_NVIDIA_EFFORT: EffortLevel = "high"
DEFAULT_NVIDIA_KEY_ENV = NVIDIA.key_env
DEFAULT_NVIDIA_BASE_URL = NVIDIA.base_url
NVIDIA_KEY_ENV_RE = keyed.KEY_ENV_RE
NVIDIA_NO_READING_REASON = NVIDIA.no_reading_reason

__all__ = [
    "DEFAULT_NVIDIA_BASE_URL", "DEFAULT_NVIDIA_EFFORT", "DEFAULT_NVIDIA_KEY_ENV", "DEFAULT_NVIDIA_MODEL",
    "FALLBACK_MIN_REMAINING_SECONDS", "NVIDIA_KEY_ENV_RE", "NVIDIA_NO_READING_REASON", "NvidiaAdapter",
    "NvidiaRunner", "build_nvidia_args", "build_nvidia_env", "default_nvidia_codex_home", "env_name_matches",
    "has_nvidia_key", "lookup_nvidia_key", "named_nvidia_model", "names_a_model", "nvidia_auth_guidance",
    "nvidia_config_flags", "nvidia_missing_key_error", "resolve_nvidia_effort", "resolve_nvidia_model",
    "strip_env_var", "validate_nvidia_key_env",
]


def default_nvidia_codex_home() -> Path:
    """Default isolated `CODEX_HOME` directory for the `nvidia` backend."""
    return Path.home() / NVIDIA.codex_home


def validate_nvidia_key_env(value: str) -> str:
    """Ensure `AGENT_BRIDGE_NVIDIA_KEY_ENV` is a valid variable name without ever echoing invalid values."""
    return keyed.validate_key_env(NVIDIA, value)


def lookup_nvidia_key(settings: Settings, *, environ: Mapping[str, str] | None = None) -> str | None:
    """Read the configured NVIDIA API key from the process environment only (never the registry)."""
    return keyed.lookup_key(NVIDIA, settings, environ=environ)


def has_nvidia_key(settings: Settings, *, environ: Mapping[str, str] | None = None) -> bool:
    """Return True if the configured NVIDIA key variable is present and non-empty."""
    return lookup_nvidia_key(settings, environ=environ) is not None


def nvidia_missing_key_error(key_env: str) -> str:
    return keyed.missing_key_error(NVIDIA, key_env)


def nvidia_auth_guidance(key_env: str) -> str:
    return keyed.auth_guidance(NVIDIA, key_env)


def names_a_model(requested: str | None) -> bool:
    """False for no model, a word for the default (default/auto/latest/inherit/cli) and the family's name alone."""
    return NVIDIA.names_a_model(requested)


def resolve_nvidia_model(settings: Settings | None, requested: str | None) -> str:
    """Always return a concrete NVIDIA model id; default/auto/latest/inherit/cli map to the NVIDIA default,
    and so does the family's name alone."""
    return NVIDIA.model(settings, requested)


def named_nvidia_model(state_dir: Path, asked: str) -> str:
    """The id a job's model name finds (`keyed.named_model`). Raises ValueError when the record says, not long ago,
    that the model cannot run."""
    return keyed.named_model(NVIDIA, state_dir, asked)


def resolve_nvidia_effort(settings: Settings | None, requested: str | None) -> str | None:
    return NVIDIA.effort(settings, requested)


def nvidia_config_flags(
    *,
    base_url: str = DEFAULT_NVIDIA_BASE_URL,
    key_env: str = DEFAULT_NVIDIA_KEY_ENV,
    is_windows: bool | None = None,
) -> list[str]:
    """Build the `-c` provider, tool, sandbox, and shell-env flags for every NVIDIA Codex launch."""
    return keyed.config_flags(NVIDIA, base_url=base_url, key_env=key_env, is_windows=is_windows)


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
    return keyed.build_args(NVIDIA, request, base=base, settings=settings, effective_model=effective_model,
                            effective_effort=effective_effort, is_windows=is_windows)


def build_nvidia_env(
    settings: Settings,
    request: RunRequest,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the isolated `nvidia` child environment with its own `CODEX_HOME` and key variable."""
    return keyed.build_env(NVIDIA, settings, request, environ=environ)


class NvidiaRunner(KeyedRunner):
    """Runs a job's turn on NVIDIA's hosted Responses API through an isolated Codex CLI."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, NVIDIA)


class NvidiaAdapter(KeyedAdapter):
    """The `nvidia` backend (`nemotron`, `nim`)."""

    def __init__(self) -> None:
        super().__init__(NVIDIA)

"""NVIDIA's hosted Responses API backend (`nvidia`), one of the providers reached with a key (`keyed.py`): its names
as the rest of the bridge and abc use them."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from agent_bridge.backends import keyed
from agent_bridge.backends.keyed import (
    NVIDIA,
    KeyedAdapter,
    KeyedRunner,
    strip_env_var,
)

if TYPE_CHECKING:
    from agent_bridge.config import EffortLevel, Settings
    from agent_bridge.models import RunRequest

DEFAULT_NVIDIA_MODEL = NVIDIA.default_model
DEFAULT_NVIDIA_EFFORT: EffortLevel = "high"
DEFAULT_NVIDIA_KEY_ENV = NVIDIA.key_env
DEFAULT_NVIDIA_BASE_URL = NVIDIA.base_url

__all__ = [
    "DEFAULT_NVIDIA_BASE_URL", "DEFAULT_NVIDIA_EFFORT", "DEFAULT_NVIDIA_KEY_ENV", "DEFAULT_NVIDIA_MODEL",
    "NvidiaAdapter", "NvidiaRunner", "build_nvidia_args", "build_nvidia_env", "default_nvidia_codex_home",
    "lookup_nvidia_key", "nvidia_config_flags", "resolve_nvidia_model", "strip_env_var", "validate_nvidia_key_env",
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


def resolve_nvidia_model(settings: Settings | None, requested: str | None) -> str:
    """Always return a concrete NVIDIA model id; default/auto/latest/inherit/cli map to the NVIDIA default,
    and so does the family's name alone."""
    return NVIDIA.model(settings, requested)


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

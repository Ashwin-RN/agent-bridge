"""Backend adapter interface, capability descriptors, quota pool metadata and shared runner helpers."""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from agent_bridge import stream_log
from agent_bridge.model_homes import DEFAULT_WORDS
from agent_bridge.status_text import MODEL_FACTS

if TYPE_CHECKING:
    from agent_bridge.config import EffortLevel, Settings
    from agent_bridge.models import JobStatus, ProviderState

logger = logging.getLogger("agent_bridge.backends.base")


def to_int(raw: Mapping[str, Any], key: str) -> int:
    val = raw.get(key)
    if isinstance(val, float) and not math.isfinite(val):  # NaN, or a figure too big for JSON (`1e400`)
        return 0
    return int(val) if isinstance(val, (int, float)) else 0


@dataclass(frozen=True, slots=True)
class Capabilities:
    """Feature and behavioural flags a backend adapter advertises to core."""

    resume: bool = True
    worktree: bool = False
    builtin_review: bool = False
    model_catalog: bool = False
    fast_tier: bool = False
    extra_dirs: bool = True
    extra_dirs_on_resume: bool = True
    # Behavioural flags that keep core free of backend-name branches.
    reports_observed_model: bool = True
    model_encodes_effort: bool = False
    cumulative_session_usage: bool = False
    tracks_native_subagents: bool = False
    strict_session_ownership: bool = False
    # A read_only job is kept so by words in its prompt only: the bridge looks for changed files itself.
    read_only_by_instruction: bool = False


@dataclass(frozen=True, slots=True)
class QuotaPoolSpec:
    """One subscription quota pool that a backend draws on and reports in quota/dashboard views."""

    pool: str
    backend: str
    label: str
    dashboard_label: str
    shared_with_own_use: bool = False
    source_label: str | None = None
    no_reading_reason: str | None = None
    quota_view_no_reading: str | None = None
    shared_note: str | None = None
    shared_note_suffix: str = "shared with your own sessions"
    default_source: str | None = None
    quota_display_order: int = 100


@dataclass(frozen=True, slots=True)
class BackendDefaults:
    """Default model, effort, and optional timeout for a backend."""

    model: str | None = None
    effort: EffortLevel | None = None
    timeout_seconds: int | None = None


def unhealthy_payload(exc: Exception) -> dict[str, Any]:
    return {
        "command_found": False,
        "healthy": False,
        "available": False,
        "command": None,
        "version": None,
        "error": f"{type(exc).__name__}: {exc}",
    }


def stdout_reader(proc: Any, handle: Callable[[str], None]) -> Callable[[], Awaitable[None]]:
    """A `read_stdout` for `run_managed_process_io`: each line of `proc`'s stdout to `handle`, its newline kept, as it
    comes; a last line without one at the end, or when the read is cancelled. Each chunk is split once."""

    async def read() -> None:
        import asyncio  # here: the status command loads this module, and must not load asyncio

        assert proc.stdout is not None
        held = bytearray()
        try:
            while chunk := await proc.stdout.read(65536):
                if b"\n" not in chunk:
                    held += chunk
                    continue
                *lines, rest = chunk.split(b"\n")
                lines[0] = bytes(held) + lines[0]
                held = bytearray(rest)
                for line in lines:
                    handle((line + b"\n").decode("utf-8", errors="replace"))
        except asyncio.CancelledError:
            if held:
                tail, held = bytes(held), bytearray()
                handle(tail.decode("utf-8", errors="replace"))
            raise
        if held:
            handle(bytes(held).decode("utf-8", errors="replace"))

    return read


def stderr_reader(proc: Any, chunks: list[bytes], slog: stream_log.StreamLog) -> Callable[[], Awaitable[None]]:
    """A `read_stderr` for `run_managed_process_io`: `proc`'s stderr, kept in `chunks` and written to the stream log."""

    async def read() -> None:
        assert proc.stderr is not None
        while chunk := await proc.stderr.read(8192):
            chunks.append(chunk)
            slog.err_chunk(chunk)

    return read


@dataclass(slots=True)
class TurnEnd:
    """How one run of a CLI ended, and what it had said on stderr."""

    stopped: bool = True  # its whole process tree is known to be gone
    timed_out: bool = False
    cancelled: bool = False
    broke_off: Exception | None = None  # what `on_line` raised to end the run (`breaks_off`)
    seconds: float = 0.0  # of work, without the clean-up of its processes
    cleanup_seconds: float | None = None
    stderr: str = ""


async def follow_turn(
    proc: Any,
    managed: Any,
    on_line: Callable[[str], None],
    *,
    started: float,
    deadline: float,
    prompt: bytes | None = None,
    prompt_unwritten: Callable[[Exception], None] | None = None,
    breaks_off: tuple[type[Exception], ...] = (),
) -> TurnEnd:
    """Follow one run of a CLI to its end: `prompt` into its stdin, each line of its stdout to `on_line`, its stderr
    kept and written to the job's stream log. A run still going at `deadline` is ended, and so is one that is cancelled:
    that is told and not raised, so that the caller can keep what the run had used."""
    import asyncio

    from agent_bridge.process_control import run_managed_process_io

    async def write_prompt() -> None:
        if prompt is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(prompt)
            await proc.stdin.drain()
        except Exception as exc:
            if prompt_unwritten is not None:
                prompt_unwritten(exc)
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    end = TurnEnd()
    stderr_chunks: list[bytes] = []
    try:
        budget = deadline - time.monotonic()
        if budget <= 0:
            end.timed_out = True
            managed.work_stopped_at = time.monotonic()
            end.stopped = await managed.terminate()
        else:
            end.stopped = await run_managed_process_io(
                proc,
                managed,
                read_stdout=stdout_reader(proc, on_line),
                read_stderr=stderr_reader(proc, stderr_chunks, stream_log.current()),
                write_stdin=write_prompt if prompt is not None else None,
                timeout=budget,
            )
    except asyncio.TimeoutError:
        end.timed_out = True
        end.stopped = managed.verified_stopped and not managed.is_alive()
    except asyncio.CancelledError:
        end.cancelled = True
    except breaks_off as exc:
        end.broke_off = exc
        end.stopped = managed.verified_stopped and not managed.is_alive()

    # The work is timed apart from the clean-up of the process tree.
    work_end = managed.work_stopped_at if managed.work_stopped_at is not None else time.monotonic()
    end.seconds = round(max(0.0, work_end - started), 2)
    if managed.last_cleanup_seconds > 0:
        end.cleanup_seconds = round(managed.last_cleanup_seconds, 2)
    elif end.timed_out:
        end.cleanup_seconds = 0.0
    end.stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    return end


async def cli_health(runner: Any) -> dict[str, Any]:
    """Whether `runner`'s CLI is found and starts, and its version, probed with no secret of a job."""
    from agent_bridge.runners import _check_cli_health, probe_env

    try:
        cmd = runner.resolve_command()
    except Exception as exc:
        return {
            "command_found": False,
            "healthy": False,
            "available": False,
            "command": None,
            "version": None,
            "error": str(exc),
        }
    healthy, version, err = await _check_cli_health(cmd, env=probe_env(getattr(runner, "_settings", None)))
    return {
        "command_found": True,
        "healthy": healthy,
        "available": healthy,
        "command": cmd,
        "version": version,
        "error": err,
    }


class BackendAdapter(ABC):
    """Single source of truth for everything specific to one CLI backend."""

    name: str
    cli_name: str
    aliases: tuple[str, ...] = ()
    featured_aliases: tuple[str, ...] = ()
    alias_model_hints: Mapping[str, str] = {}
    capabilities: Capabilities = Capabilities()
    quota_pools: tuple[QuotaPoolSpec, ...] = ()
    dashboard_order: int = 100
    @property
    def default_model_placeholder(self) -> str | None:
        facts = MODEL_FACTS.get(self.name)
        return facts.placeholder if facts is not None else None

    @property
    def default_model_label(self) -> str:
        facts = MODEL_FACTS.get(self.name)
        return facts.default_label if facts is not None else f"{self.name}'s default model"

    # --- Aliases and quota pools ---

    def selectable_names(self) -> tuple[str, ...]:
        """Canonical name followed by any featured aliases offered when a backend is required."""
        return (self.name, *self.featured_aliases)

    def all_alias_keys(self) -> tuple[str, ...]:
        """Every lowercase name/alias accepted for this backend, canonical name first."""
        keys: list[str] = [self.name.lower()]
        for alias in self.aliases:
            low = alias.strip().lower()
            if low and low not in keys:
                keys.append(low)
        return tuple(keys)

    def resolve_alias_model_hint(self, alias: str, model: str | None) -> str | None:
        if model and model.strip():
            return model.strip()
        return self.alias_model_hints.get(alias.strip().lower())

    def classify_quota_pool(self, model: str | None = None) -> str:
        if self.quota_pools:
            return self.quota_pools[0].pool
        return self.name

    @property
    def has_quota_readout(self) -> bool:
        """Whether this adapter overrides `read_quota` to report live or cached quota readings."""
        return type(self).read_quota is not BackendAdapter.read_quota

    def effective_quota_pools(self) -> tuple[QuotaPoolSpec, ...]:
        """Quota pools this backend draws on: declared specs, or a default pool named after the backend."""
        no_readout = f"{self.name} has no quota read-out."
        if not self.quota_pools:
            return (
                QuotaPoolSpec(
                    pool=self.name,
                    backend=self.name,
                    label=self.name,
                    dashboard_label=self.name,
                    no_reading_reason=no_readout,
                    quota_view_no_reading=no_readout,
                    quota_display_order=100,
                ),
            )
        if self.has_quota_readout:
            return self.quota_pools
        return tuple(
            replace(
                spec,
                no_reading_reason=spec.no_reading_reason or no_readout,
                quota_view_no_reading=spec.quota_view_no_reading or no_readout,
            )
            for spec in self.quota_pools
        )

    # --- Defaults and request validation ---

    def defaults(self, settings: Settings) -> BackendDefaults:
        return BackendDefaults(timeout_seconds=settings.default_timeout_seconds)

    def resolve_model_and_effort(
        self,
        settings: Settings,
        requested_model: str | None,
        requested_effort: str | None,
    ) -> tuple[str | None, str | None]:
        defs = self.defaults(settings)
        raw = (requested_model or "").strip()
        if raw.lower() in DEFAULT_WORDS:
            model: str | None = None
        elif raw:
            model = raw
        else:
            model = defs.model
        effort = (
            requested_effort.strip().lower()
            if requested_effort and requested_effort.strip()
            else defs.effort
        )
        return model, effort

    def extra_dirs_on_resume_error(self) -> str:
        return f"extra_dirs is not supported when resuming a {self.name} session."

    # --- Binary discovery and health ---

    @abstractmethod
    def resolve_command(self, settings: Settings) -> list[str]:
        """Return argv prefix locating the CLI without going through a shell."""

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
        defs = self.defaults(settings)
        return {
            "backend": self.name,
            "cli": self.cli_name,
            "default_model": defs.model,
            "default_effort": defs.effort,
            **health,
        }

    # --- Stream description and redaction ---

    def describe_event(self, event: dict[str, Any]) -> str | None:
        return None

    def stream_log_redactor(self, settings: Settings) -> Callable[[str], str] | None:
        """The redaction this backend applies to text it stores or returns, for the job's stream log."""
        _ = settings
        return None

    # --- Optional quota reader & pool extraction ---

    async def read_quota(
        self,
        runner: Any,
        *,
        store: Any,
        db_call: Callable[..., Awaitable[Any]],
        ttl_seconds: float,
        save_to_cache: bool = True,
    ) -> dict[str, Any] | None:
        _ = (runner, store, db_call, ttl_seconds, save_to_cache)
        return None

    def extract_job_quota(self, provider_metrics: dict[str, Any] | None) -> dict[str, Any] | None:
        _ = provider_metrics
        return None

    def merge_cached_quota(
        self,
        previous: dict[str, Any] | None,
        new: dict[str, Any],
    ) -> dict[str, Any]:
        _ = previous
        return new

    def extract_quota_windows(
        self,
        reading: dict[str, Any],
    ) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
        """Extract `(windows_by_pool, unrecognised_groups)` from a status=='ok' reading."""
        if not isinstance(reading, dict) or reading.get("status") != "ok":
            return {}, []
        if not self.quota_pools:
            return {}, []
        windows = [w for w in reading.get("windows") or [] if isinstance(w, dict)]
        return {self.quota_pools[0].pool: windows}, []

    def format_unrecognised_quota_group(self, group_name: str) -> tuple[str, str, str]:
        """Return `(pool_key, reason, failed_label)` for an unrecognised quota group."""
        key = f"{self.name}_unknown"
        return key, f"unrecognised {self.name} group: {group_name}", f"{key} ({group_name})"

    def enrich_quota_reading(
        self,
        reading: dict[str, Any],
        enrich_window: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        if isinstance(reading.get("windows"), list):
            if self.quota_pools:
                reading["pool"] = reading.get("pool") or self.quota_pools[0].pool
            reading["windows"] = [enrich_window(w) for w in reading["windows"]]
        return reading

    # --- Failure and cancellation hooks ---

    def classify_failure(
        self,
        *,
        exit_code: int | None,
        error_text: str | None,
        stderr_text: str | None,
        timed_out_locally: bool = False,
        process_stopped: bool = True,
    ) -> tuple[JobStatus, str, ProviderState, str] | None:
        _ = (exit_code, error_text, stderr_text, timed_out_locally, process_stopped)
        return None

    def remote_turn_cancel_error(self) -> str:
        return "Job cancelled while the remote turn may still be running."

    def remote_turn_cancel_guidance(self, job_id: str) -> str:
        return (
            "The session stays blocked until confirmed. Confirm that this turn has ended "
            f"(and inspect git status/diff for edits), then resume with confirm_prior_job_id={job_id!r}."
        )

    # --- Runner creation ---

    @abstractmethod
    def create_runner(self, settings: Settings) -> Any:
        """Return the runner that starts this backend's CLI for a job."""


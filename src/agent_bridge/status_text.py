"""The one status line for a bridge job, built in one place.

`codex · requested gpt-6.2-sol · xhigh · running 2m10s · reading jobs.py`

Pure functions over a job mapping (a `jobs` row as a dict, or any mapping with the same keys). No I/O
and no imports from the rest of the package at load, so the status command, the server's tool replies and
progress notifications can all use it without paying for anything else. Only `line_model`, which reads a
line back for abc's window, imports the config and the job model, and only when it is called.

Every value that reaches the line is sanitised first: a job's activity can carry command text from a
subagent, and a label or model name comes from a caller, so none of them may move the cursor, clear
the screen or start a line of their own.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, NamedTuple


class ModelFacts(NamedTuple):
    """What a job's line needs to know of a backend to name its model."""

    placeholder: str | None  # the model id that stands for the CLI's own default
    default_label: str  # how the line names that default
    reports_observed: bool  # whether the CLI says which model it ran


# Kept here, so that a line imports no backend; each adapter reads its own facts from this table. A backend not in
# it (one registered at run time) is asked through the registry.
MODEL_FACTS: dict[str, ModelFacts] = {
    "codex": ModelFacts("codex-default", "Codex's default model", False),
    "nvidia": ModelFacts("nvidia-default", "NVIDIA's default model", False),
    "openrouter": ModelFacts("openrouter-default", "OpenRouter's default model", False),
    "claude": ModelFacts(None, "Claude's default model", True),
    "neon": ModelFacts(None, "agy's default model", True),
}

SEP = " · "
ELLIPSIS = "…"
ACTIVE_STATUSES: frozenset[str] = frozenset({"queued", "running"})
WINDOW_CLOSED = "window closed"
ACTIVITY_MAX_CHARS = 60
ACTIVITY_STALE_SECONDS = 30.0
REQUESTED = "requested "  # before a model the bridge set a job to that its CLI has not named yet

# Escape sequences first (CSI with its parameters, OSC up to BEL or ST, then any other two-byte
# escape), so their printable tails go with them; then every remaining control or invisible
# formatting character: C0, DEL, C1 (0x9b is an 8-bit CSI), zero-width and bidi controls, and
# the Unicode line and paragraph separators.
_ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|\x1b[@-Z\\-_]"
    r"|\x9b[0-?]*[ -/]*[@-~]"
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁩﻿]")
_SPACE_RE = re.compile(r"\s+")


def sanitize(value: Any, max_chars: int | None = None) -> str:
    """One printable line: escapes and control characters removed, whitespace collapsed, truncated."""
    if value is None:
        return ""
    text = str(value)
    text = _ANSI_RE.sub(" ", text)
    text = _CONTROL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    if max_chars is not None:
        text = truncate(text, max_chars)
    return text


def truncate(text: str, width: int) -> str:
    """Cut `text` to at most `width` characters, ending in an ellipsis when anything was cut."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return ELLIPSIS
    return text[: width - 1].rstrip() + ELLIPSIS


def format_duration(seconds: float | None) -> str:
    """`12s`, `2m10s`, `1h03m`."""
    if seconds is None or not math.isfinite(seconds):
        return ""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def model_facts(backend: str) -> ModelFacts | None:
    """`backend`'s facts, None for a name no backend has."""
    facts = MODEL_FACTS.get(backend)
    if facts is None:
        from agent_bridge.backends.registry import get_adapter_optional

        adapter = get_adapter_optional(backend)
        if adapter is not None:
            facts = ModelFacts(adapter.default_model_placeholder, adapter.default_model_label,
                               adapter.capabilities.reports_observed_model)
    return facts


def model_label(job: Mapping[str, Any]) -> str:
    """The model as the bridge actually knows it: observed, requested, or the CLI's default."""
    facts = model_facts(sanitize(job.get("backend")).lower())
    reported = sanitize(job.get("model"))
    model = reported or sanitize(job.get("requested_model"))
    placeholder = facts.placeholder if facts is not None else None
    if placeholder and model == placeholder:
        model = ""
    source = sanitize(job.get("model_source")).lower()
    if source not in {"observed", "requested", "default"}:
        reports_observed = facts.reports_observed if facts is not None else True
        if not reports_observed:
            source = "requested" if model else "default"
        elif reported:
            source = "observed"
        elif model:
            source = "requested"
        else:
            return ""
    if source == "default":
        return facts.default_label if facts is not None else "default model"
    if not model:
        return ""
    if source == "requested":
        return f"{REQUESTED}{model}"
    return model


def line_model(line: Any) -> str | None:
    """The model a job's line names (`format_job_line`, its `model_label` read back): the one the CLI said it runs, or
    the one the bridge set the job to (`requested ...`, on agy the resolver's pick, which can be of another maker than
    the model asked for). None when the line names none: the CLI's default, a model not known yet (the part is then
    left out, so the second part is the effort or the status), or text that is not a job's line."""
    from typing import get_args

    # Imported here, not at the top: building a line needs neither, and models imports this module.
    from agent_bridge.config import EffortLevel
    from agent_bridge.models import JobStatus

    parts = line.split(SEP) if isinstance(line, str) else []
    facts = model_facts(parts[0].strip().lower()) if len(parts) >= 3 else None
    if facts is None:
        return None
    label = parts[1].strip()
    if label.startswith(REQUESTED):
        return label[len(REQUESTED):].strip() or None
    statuses = {*get_args(JobStatus), WINDOW_CLOSED.split(" ", 1)[0]}
    if label == facts.default_label or label in get_args(EffortLevel) or label.split(" ", 1)[0] in statuses:
        return None
    return label or None


def elapsed_seconds(job: Mapping[str, Any], *, now: float) -> float | None:
    """Time since the job started (or was queued); a finished job's own duration."""
    status = str(job.get("status") or "")
    if status not in ACTIVE_STATUSES and status != WINDOW_CLOSED:
        duration = _num(job.get("duration_seconds"))
        if duration is not None:
            return duration
        started, finished = _num(job.get("started_at")), _num(job.get("finished_at"))
        if started is not None and finished is not None:
            return max(0.0, finished - started)
        return None
    since = _num(job.get("started_at"))
    if since is None:
        since = _num(job.get("created_at"))
    if since is None:
        return None
    return max(0.0, now - since)


def status_part(job: Mapping[str, Any], *, now: float, with_word: bool = True) -> str:
    status = sanitize(job.get("display_status") or job.get("status"))
    elapsed = format_duration(elapsed_seconds(job, now=now))
    if not with_word:
        return elapsed or status
    return " ".join(p for p in (status, elapsed) if p)


def activity_part(job: Mapping[str, Any], *, now: float) -> str:
    activity = sanitize(job.get("last_activity"), ACTIVITY_MAX_CHARS)
    if not activity:
        return ""
    at = _num(job.get("last_activity_at"))
    if at is not None and now - at > ACTIVITY_STALE_SECONDS:
        activity += f" ({format_duration(now - at)} ago)"
    return activity


def line_parts(
    job: Mapping[str, Any], *, now: float, long: bool = False, compact: bool = False
) -> list[str]:
    """The line's parts in order, each already sanitised; unknown parts are left out."""
    parts = [sanitize(job.get("backend")), model_label(job)]
    if compact:
        parts.append(status_part(job, now=now, with_word=False))
        return [p for p in parts if p]
    parts += [sanitize(job.get("effort")), status_part(job, now=now), activity_part(job, now=now)]
    if long:
        parts += [sanitize(job.get("label"), 40), sanitize(job.get("quota_pool"))]
    return [p for p in parts if p]


def format_job_line(
    job: Mapping[str, Any],
    *,
    now: float,
    width: int | None = None,
    long: bool = False,
    compact: bool = False,
) -> str:
    """`codex · requested gpt-6.2-sol · xhigh · running 2m10s · reading jobs.py`.

    `long` adds the label and the quota pool; `compact` keeps only backend, model and elapsed time
    (the form used when several jobs share one line). `width` truncates the whole line.
    """
    line = SEP.join(line_parts(job, now=now, long=long, compact=compact))
    return truncate(line, width) if width is not None else line


def clean_prefix(prefix: str) -> str:
    """A caller's prefix, sanitised, keeping one trailing space if it ended in whitespace."""
    clean = sanitize(prefix)
    return clean + " " if clean and prefix[-1:].isspace() else clean


def format_summary_line(
    jobs: list[Mapping[str, Any]], *, now: float, width: int | None = None, prefix: str = ""
) -> str:
    """One line for a host's status line: nothing, one job's full line, or `N jobs: a | b`."""
    prefix = clean_prefix(prefix)
    if not jobs:
        return ""
    if len(jobs) == 1:
        line = prefix + format_job_line(jobs[0], now=now)
    else:
        body = " | ".join(format_job_line(j, now=now, compact=True) for j in jobs)
        line = f"{prefix}{len(jobs)} jobs: {body}"
    return truncate(line, width) if width is not None else line

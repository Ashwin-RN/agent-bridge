"""How each model did at each kind of job: a row a run in abc's own counts (`trace.py`, kind `job`), added up for `/jobs`
with the jobs the bridge picked a model for. Counts only. They are shown to the owner and change no choice."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

from agent_bridge import model_names, pick
from agent_bridge.chat import trace
from agent_bridge.chat.agents.job import Job
from agent_bridge.chat.agents.replies import token_sums

OUTCOMES = {"finished": "done", "failed": "failed", "stopped": "stopped", "again": "given more to do after"}
BRIDGE = {"completed": "finished", "failed": "failed", "timed_out": "failed", "cancelled": "stopped"}


def _row(job: Job, counts: dict[str, float]) -> trace.Row:
    chosen, ready = job.chosen, job.ready
    model = "-".join((chosen.label or "").split())
    return trace.Row("job", job.kind, counts, session_id=trace.safe_id(job.session_id),
                     parent_session_id=trace.safe_id(job.lead_session), route=chosen.route,
                     model=trace.safe_model(model, chosen.route),
                     effort=trace.safe_effort(chosen.effort or (ready.effort if ready is not None else None)))


def ended(state_dir: Path, job: Job, tokens: dict[str, int]) -> None:
    """Counts a run that ended. A job is counted as done once, however often it was given more to do."""
    total, cached = token_sums(tokens) or (0, 0)
    counts: dict[str, float] = {"tokens": max(0, total - cached), "wall_s": round(job.seconds(), 1)}
    if job.run == 1 or job.outcome == "failed":
        counts[str(job.outcome)] = 1
    trace.writer_for(state_dir).rows([_row(job, counts)])


def again(state_dir: Path, job: Job) -> None:
    """Counts that more was asked of a job that had ended, or that it was started over."""
    trace.writer_for(state_dir).rows([_row(job, {"again": 1})])


def counts(state_dir: Path) -> dict[str, dict[str, Counter[str]]]:
    """By kind of job, then by model and level: how many did what, and their tokens. Empty when nothing is counted or
    the database cannot be read. Writes nothing."""
    out: dict[str, dict[str, Counter[str]]] = {}

    def add(kind: str, model: str | None, effort: str | None, what: dict[str, float]) -> None:
        if kind in pick.KINDS and model:
            out.setdefault(kind, {}).setdefault(pick.spoken(model, effort), Counter()).update(what)

    with contextlib.suppress(sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        conn = trace._open_ro(state_dir)
        if conn is None:
            return out
        with contextlib.closing(conn):
            if trace._table_state(conn) == "ours":
                for name, model, effort, raw in conn.execute(
                        f"SELECT name, model, effort, counts_json FROM {trace.TABLE} WHERE kind = 'job'"):
                    add(name, model, effort, json.loads(raw))
            for model, effort, status, usage, metrics in conn.execute(
                    "SELECT model, effort, status, usage_json, provider_metrics_json FROM jobs "
                    "WHERE provider_metrics_json LIKE '%\"pick\"%'"):
                if status in BRIDGE:
                    add((json.loads(metrics).get("pick") or {}).get("kind"), model, effort,
                        {BRIDGE[status]: 1, "tokens": json.loads(usage or "{}").get("total_tokens") or 0})
    return out


def lines(state_dir: Path) -> list[str]:
    """A line for each kind of job that was given out, the model it went to most often first."""
    out = []
    for kind, models in sorted(counts(state_dir).items(), key=lambda one: list(pick.KINDS).index(one[0])):
        said = []
        for name, count in sorted(models.items(), key=lambda one: -sum(one[1][key] for key in ("finished", "failed", "stopped"))):
            jobs = sum(count[key] for key in ("finished", "failed", "stopped"))
            did = ", ".join(f"{count[key]:g} {word}" for key, word in OUTCOMES.items() if count[key])
            each = f", {count['tokens'] / jobs:,.0f} tokens each" if jobs and count["tokens"] else ""
            said.append(f"{name}: {did}{each}")
        out.append(f"{kind:<9} {'; '.join(said)}")
    return out

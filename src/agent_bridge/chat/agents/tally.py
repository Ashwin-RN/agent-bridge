"""How each model did at each kind of job: a row a run in abc's own counts (`trace.py`, kind `job`), added up for `/jobs`
with the jobs the bridge picked a model for. Counts only. They are shown to the owner and change no choice."""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from agent_bridge import pick
from agent_bridge.backends import model_health
from agent_bridge.chat import trace
from agent_bridge.chat.agents.job import Job
from agent_bridge.chat.agents.replies import token_sums

OUTCOMES = {"finished": "done", "failed": "failed", "stopped": "stopped", "again": "given more to do after"}
_LEVEL = re.compile(r"(.+?)(?:-(low|medium|high|xhigh))?")
BRIDGE = {"completed": "finished", "failed": "failed", "timed_out": "failed", "cancelled": "stopped"}


def _row(job: Job, counts: dict[str, float]) -> trace.Row:
    """The model is the one its plan lists: a name typed for one that is not listed is not written down."""
    chosen, ready = job.chosen, job.ready
    model = "-".join(re.findall(r"[A-Za-z0-9.]+", _name(chosen.route, chosen.model or "", chosen.listed or "")))
    return trace.Row("job", job.kind, counts, session_id=trace.safe_id(job.session_id),
                     parent_session_id=trace.safe_id(job.lead_session), route=chosen.route,
                     model=trace.safe_model(model, chosen.route),
                     effort=trace.safe_effort(chosen.effort or (ready.effort if ready is not None else None)))


def _name(route: str, model: str, label: str) -> str:
    return model_health.spoken(model) if label and route in model_health.PROVIDERS else label


def ended(state_dir: Path, job: Job, tokens: dict[str, int]) -> None:
    """Counts a run that ended. A job counts once, by how its first run ended, however often it was given more to do."""
    total, cached = token_sums(tokens) or (0, 0)
    counts: dict[str, float] = {"tokens": max(0, total - cached), "wall_s": round(job.seconds(), 1)}
    if job.run == 1:
        counts[str(job.outcome)] = 1
    trace.writer_for(state_dir).rows([_row(job, counts)])


def again(state_dir: Path, job: Job) -> None:
    """Counts that more was asked of a job that had ended, or that it was started over."""
    trace.writer_for(state_dir).rows([_row(job, {"again": 1})])


def counts(state_dir: Path) -> dict[str, dict[str, Counter[str]]]:
    """By kind of job, then by model and level: how many did what, and their tokens. Empty when nothing is counted or
    the database cannot be read. Writes nothing."""
    out: dict[str, dict[str, Counter[str]]] = {}
    names = {(pick.AGENTS[one.agent], one.model): _name(one.agent, one.model, one.label) for one in pick.listed(state_dir)}

    def add(kind: str | None, route: str, model: str | None, effort: str | None, what: dict[str, float]) -> None:
        if kind in pick.KINDS:
            name = pick.spoken(model, effort) if model else f"another model on {route}"
            out.setdefault(kind, {}).setdefault(name, Counter()).update(what)

    def add_bridge(backend: str, model: str | None, effort: str | None, status: str, usage: str | None, raw: str) -> None:
        picked, used = json.loads(raw)["pick"], json.loads(usage or "{}")
        # agy's total leaves out what came from the cache; the others' holds it.
        cached = 0 if backend.startswith(("neon", "agy")) else used.get("cached_tokens") or 0
        if status in BRIDGE and (level := _LEVEL.fullmatch(model or "")) is not None:  # agy's ids end in the level
            model = names.get((backend, level[1]), level[1])
            add(picked["kind"], backend, names.get((backend, model), model), effort or level[2],
                {BRIDGE[status]: 1, "tokens": max(0, (used.get("total_tokens") or 0) - cached)})

    with contextlib.suppress(sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        conn = trace._open_ro(state_dir)
        if conn is None:
            return out
        with contextlib.closing(conn):
            if trace._table_state(conn) == "ours":
                for kind, route, model, effort, raw in conn.execute(
                        f"SELECT name, route, model, effort, counts_json FROM {trace.TABLE} WHERE kind = 'job'"):
                    add(kind, route, model, effort, json.loads(raw))
            for row in conn.execute("SELECT backend, model, effort, status, usage_json, provider_metrics_json FROM jobs "
                                    "WHERE provider_metrics_json LIKE '%\"pick\"%'"):
                with contextlib.suppress(ValueError, TypeError, KeyError, AttributeError):  # one that cannot be read
                    add_bridge(*row)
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

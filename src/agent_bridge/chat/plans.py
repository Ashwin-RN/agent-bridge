"""What is left of each plan, for abc's window, from the bridge's own reader (`quota.read_plans`) and the readings it
keeps: every plan for `/usage` (`show`), and for a conversation its plan has just refused, which allowance ran out and
when it resets (`out`); and for the choice of a job's model (`freshen`). Read only when one of them asks, so a start and
a turn cost nothing more."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_bridge import pick
from agent_bridge.chat.contract import PlanLimits, RateLimit

FIVE_HOUR, WEEK = "5-hour limit", "weekly limit"
USED_UP = 2.0  # percent left at which a plan that refused a turn counts as used up (the quota view's own "exhausted")
NOW = -1.0  # a kept reading's longest age, for one that must be new
NOT_HERE = "not installed on this PC"
NO_FIGURE = "no figure: not signed in, or a plan that reports none"
UNREAD = "not read now: {why}"
SIGNED_OUT = "not signed in"
NO_LIMITS = "reports no limits"
NOTHING_NEWER = "no newer figure"
PICKED_BY = 600.0  # seconds: how old a reading a job's model may be picked by
FRESH = 120.0  # seconds: an older reading is what was kept, given in place of one that failed (Claude's reader does)


class Unread(Exception):
    """The plan did not say what is left of it."""


@dataclass(frozen=True)
class Out:
    """The allowance of a plan that ran out."""

    name: str
    resets: datetime | None

    @property
    def five_hour(self) -> bool:
        return self.name == FIVE_HOUR


class Plans:
    def __init__(self, state_dir: Path, settings: Callable[[], Any]) -> None:
        self.state_dir, self._settings = Path(state_dir), settings
        self._store: Any = None
        self._runners: dict[str, Any] = {}
        self._opening = asyncio.Lock()
        self._freshened: dict[str, float] = {}  # by backend, when `freshen` last asked its plan

    async def _read(self, backends: Iterable[str], ttl: float) -> dict[str, Any]:
        from agent_bridge.quota import read_plans

        return await read_plans(backends, registry=self._registry(), runner_for=self._runner, store=await self._kept(),
                                db_call=asyncio.to_thread, ttl_seconds=ttl)

    @staticmethod
    def _registry() -> Any:
        from agent_bridge.backends.registry import get_default_registry

        return get_default_registry()

    def _runner(self, backend: str) -> Any:
        if backend not in self._runners:
            self._runners[backend] = self._registry().get(backend).create_runner(self._settings())
        return self._runners[backend]

    async def _kept(self) -> Any:
        """The bridge's store, where it keeps the readings."""
        from agent_bridge.storage import BridgeStore

        async with self._opening:
            if self._store is None:
                self._store = await asyncio.to_thread(BridgeStore, self.state_dir,
                                                      max_stored_jobs=self._settings().max_stored_jobs)
        return self._store

    async def freshen(self) -> None:
        """Reads again the plans whose kept reading is older than `PICKED_BY`. One that does not answer keeps its old
        reading and is left alone as long. A provider reached with a key has no plan to read."""
        from agent_bridge.backends import keyed

        now = time.monotonic()
        names = [adapter.name for adapter in self._registry().adapters()
                 if adapter.quota_pools and adapter.name not in keyed.PROVIDERS
                 and now - self._freshened.get(adapter.name, float("-inf")) >= PICKED_BY]
        self._freshened.update(dict.fromkeys(names, now))
        await asyncio.gather(*(self._read([name], PICKED_BY) for name in names), return_exceptions=True)

    async def out(self, route: str, model: str | None, waited: str | None = None) -> Out | None:
        """The allowance that keeps `model` on `route` from going on, by what the plan says now; None when none does.
        One of which a little is left counts too, as plans round: after a refusal the one with least left, and once
        its reset was `waited` for, that one alone. With several used up alike it is the week, until the last of them
        resets. Raises `Unread` when the plan does not say."""
        from agent_bridge.backends import keyed
        from agent_bridge.config import classify_quota_pool
        from agent_bridge.quota import build_quota_view

        backend = pick.AGENTS.get(route, route)
        if backend in keyed.PROVIDERS:
            return None  # a provider reached with a key counts requests, not a plan's hours
        try:
            reading = (await self._read([backend], NOW)).get(backend) or {}
        except Exception as exc:  # noqa: BLE001 - a CLI that does not answer, a store that is locked
            raise Unread(str(exc)) from exc
        if reading.get("status") != "ok" or reading.get("cached") or _older(reading, FRESH):
            raise Unread(str(reading.get("error") or "no new reading"))
        pool = classify_quota_pool(backend, model)
        entry = next((one for one in build_quota_view({backend: reading})["pools"] if one["pool"] == pool), {})
        windows = [(FIVE_HOUR, entry.get("five_hour")), (WEEK, entry.get("weekly")),
                   *((f"{week['label']} limit", week) for week in entry.get("one_model_weeks") or ()
                     if _counts(week["label"], model))]
        used_up = [(window["left_percent"], Out(name, _time(window.get("reset_time")))) for name, window in windows
                   if window and window["left_percent"] is not None
                   and window["left_percent"] <= (USED_UP if waited in (None, name) else 0.0)]
        now = datetime.now(timezone.utc)
        ahead = [(left, one) for left, one in used_up if one.resets is None or one.resets > now]
        if used_up and not ahead:
            raise Unread("a reading from before the reset")
        least = min((left for left, _ in ahead), default=0.0)
        out = [one for left, one in ahead if left == least]
        if not out:
            return None
        name = next((one.name for one in out if not one.five_hour), FIVE_HOUR)
        return Out(name, None if any(one.resets is None for one in out) else max(one.resets for one in out if one.resets))

    async def show(self, tell: Callable[[PlanLimits], None], but: str | None = None) -> None:
        """Tells what is left of every plan but the one of the route `but`: first as last read, then as each says now."""
        settings = self._settings()
        here = pick.AGENTS.get(but, but) if but else None
        adapters = [one for one in self._registry().adapters() if one.quota_pools and one.name != here]
        old = {adapter.name: _plans(adapter, await self._last(adapter.name)) for adapter in adapters}
        order = {spec.pool: spec.quota_display_order for adapter in adapters for spec in adapter.quota_pools}
        for plan in sorted((plan for plans in old.values() for plan in plans), key=lambda plan: order[plan.plan]):
            tell(dataclasses.replace(plan, note=None, reading=True))

        async def ask(adapter: Any) -> None:
            said = await self._say(adapter, settings)
            if len(said) > 1 and not any(plan.limits for plan in (*said, *old[adapter.name])):  # one line says it
                title = adapter.quota_pools[0].source_label or said[0].title
                said = (dataclasses.replace(said[0], title=title), *(dataclasses.replace(p, note=None) for p in said[1:]))
            for plan, before in zip(said, old[adapter.name]):
                # what was last read stays, with its age, beside why there is nothing newer
                tell(plan if plan.limits else dataclasses.replace(before, title=plan.title, note=plan.note))

        await asyncio.gather(*(ask(adapter) for adapter in adapters))

    async def _last(self, backend: str) -> dict[str, Any] | None:
        try:
            return await asyncio.to_thread((await self._kept()).get_cached_quota, backend, float("inf"))
        except Exception:  # noqa: BLE001 - no store to read: what the plan says now still comes
            return None

    async def _say(self, adapter: Any, settings: Any) -> tuple[PlanLimits, ...]:
        try:
            adapter.resolve_command(settings)
        except Exception:  # noqa: BLE001 - whatever keeps it from being found
            return _plans(adapter, None, NOT_HERE)
        try:
            reading = (await self._read([adapter.name], settings.quota_cache_ttl_seconds)).get(adapter.name)
        except Exception as exc:  # noqa: BLE001 - said in the plan's line
            return _plans(adapter, None, UNREAD.format(why=str(exc) or type(exc).__name__))
        return _plans(adapter, reading, NOTHING_NEWER if _older(reading, FRESH + settings.quota_cache_ttl_seconds) else None)


def _older(reading: Mapping[str, Any] | None, seconds: float) -> bool:
    read_at = _time((reading or {}).get("fetched_at"))
    return read_at is not None and (datetime.now(timezone.utc) - read_at).total_seconds() > seconds


def _counts(label: str, model: str | None) -> bool:
    """Whether a week of one model alone ("Week, Fable") is of `model`; so too when the model is not known by name."""
    return model in (None, "", "default") or label.rsplit(", ", 1)[-1].lower() in str(model).lower()


def _time(text: Any) -> datetime | None:
    from agent_bridge.quota import _parse_iso_utc

    return _parse_iso_utc(text) if isinstance(text, str) else None


def _plans(adapter: Any, reading: Mapping[str, Any] | None, note: str | None = None) -> tuple[PlanLimits, ...]:
    """The plans of one CLI (agy has two) as `/usage` shows them, from a reading of the bridge's, or with `note` alone.
    A `note` stands beside the figures too."""
    from agent_bridge.quota import build_quota_view

    view = {one["pool"]: one for one in build_quota_view({adapter.name: dict(reading)} if reading else {})["pools"]}
    plans = []
    for spec in adapter.quota_pools:
        entry = view[spec.pool]
        limits = tuple(
            RateLimit(name, used_percent=round(100.0 - window["left_percent"], 1), resets_at=window.get("reset_time"),
                      label=label)
            for name, label, window in (
                ("five_hour", "5-hour window", entry["five_hour"]), ("weekly", "Week", entry["weekly"]),
                *((week["label"], week["label"], week) for week in entry.get("one_model_weeks") or ()))
            if window and window.get("left_percent") is not None)
        why = note or None if limits else note or _why(adapter.name, (reading or {}).get("error"), entry["note"])
        plans.append(PlanLimits(spec.pool, spec.dashboard_label, limits,
                                read_at=(reading or {}).get("fetched_at") if limits else None, note=why))
    return tuple(plans)


def _why(name: str, error: str | None, note: str | None) -> str | None:
    """Why a plan has no figure, in one line."""
    if error:
        return SIGNED_OUT if "authentication required" in error else UNREAD.format(why=error)
    return {"claude": NO_FIGURE, "nvidia": NO_LIMITS}.get(name, note)

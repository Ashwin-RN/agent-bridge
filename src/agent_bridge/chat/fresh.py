"""abc keeps itself current: the models each plan lists, the plan words beside them, and newer versions of the CLIs.

A window's `Refresher` runs beside the session, never in its start: `FIRST_AFTER` seconds after the window is ready it
asks the agent the window is on for its list and looks up the CLIs' versions; the other agents' lists and the public
scores wait until `/model` or `/jobs` first needs them (`rest`), else `REST_AFTER` seconds; then every `EVERY` seconds
it asks each agent on this PC what it offers now. No message is sent, so no plan is used:
Claude Code and Codex are asked over their own protocols (`one_shot.py`), agy with `agy models`, NVIDIA's and
OpenRouter's endpoints with their list request (`GET /models`, free; of OpenRouter only the free ids it prices at 0 are
kept, and its key's count of today's free requests, `GET /key`, also free, is the column's plan words). What they
say goes into the picker's file (`models_seen.refreshed`), which the bridge reads for the names it gives the lead agent
(`model_names.py`). One notice names what is new and what went; a first list, a list that could not be read and an
empty one say nothing and change nothing. Windows share the file, and one that finds it younger than `SHARED_FOR` asks
nothing.

Beside the reading of NVIDIA's or OpenRouter's list, once its record of which models answer is `CHECK_EVERY` old or
there is none, `check` asks each listed model for a very short answer (`model_health.check`; of OpenRouter, only once
its key's credit limit reads 0, and only the free models priced at 0) on a thread of its own, and nothing waits
for it. This uses a few free requests of the provider, never a plan's; it never runs in a window's start nor before a
job. The picker reads that record each time it is opened (`models_seen.by_health`).

Newer versions: once a day npm's registry is asked for the `latest` tag of Claude Code and of Codex, with nothing about
the PC or its owner in the request. agy updates itself. Nothing is installed here: `/update` asks for it, and
`updates.py` does it after the window has closed. `"updates": "off"` in the settings (`/update off`) asks the registry nothing."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import re
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge import pick, scores
from agent_bridge.backends import model_health
from agent_bridge.chat import models_seen
from agent_bridge.chat.contract import ModelChoice, RateLimit
from agent_bridge.config import classify_quota_pool

FIRST_AFTER = 3.0
REST_AFTER = 120.0  # after the first round, the other agents and the scores when nothing has asked for them yet
EVERY = 4 * 3600.0
SHARED_FOR = 30 * 60.0
VERSIONS_FOR = 24 * 3600.0
CHECK_EVERY = 24 * 3600.0  # a provider's models are checked at most this often, beside the reading of its list
CHECK_FOR = 120.0  # seconds a check goes on asking; the models not asked by then are asked at the next
CHECKS: dict[str, threading.Thread] = {}  # the last check started in this process, by provider
NAMED_MOST = 3  # models named in a notice; the rest are counted
PLANS = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "nvidia": "NVIDIA", "openrouter": "OpenRouter"}
TOOLS = {"claude": "Claude Code", "codex": "Codex"}
PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
TAGS_URL = "https://registry.npmjs.org/-/package/{package}/dist-tags"
TAGS_MAX_BYTES = 2 * 1024 * 1024
MOVED = "Jobs of this kind now go to {new} (it was {old}): {kinds}. /jobs shows them and changes it back."
NEW = "New on your {agent} plan: {names}"
GONE = "No longer on your {agent} plan: {names}"
HERE = "A new window has {it} in its list."
OUTDATED = "{agent} {latest} is out; this PC has {have}."
HOW = "Type /update and abc installs {it} when you close this window."
QUEUED = "{it} installed when you close this window."


@dataclass(frozen=True)
class Listed:
    """What one agent offers now."""

    models: tuple[ModelChoice, ...]
    efforts: tuple[str, ...] = ()
    plan: str = ""


@dataclass(frozen=True)
class Outdated:
    agent: str
    have: str
    latest: str


def plan_words(limits: Sequence[RateLimit]) -> str:
    """The plan window with the least left, in the few words a column has."""
    known = [limit for limit in limits if limit.used_percent is not None]
    if not known:
        return ""
    least = max(known, key=lambda limit: limit.used_percent or 0)
    return f"{(least.label or least.name).replace('_', ' ')} {max(0, 100 - (least.used_percent or 0)):.0f}% left"


async def read(agent: str, settings: Any) -> Listed | None:
    """What `agent` offers now, or None when it is not on this PC or did not say. Raises nothing."""
    try:
        return await _READERS[agent](settings)
    except Exception:  # noqa: BLE001 - not installed, not signed in, changed: the list kept stays
        return None


async def _claude(settings: Any) -> Listed | None:
    from agent_bridge.backends.claude import read_claude_plan, resolve_claude_command
    from agent_bridge.chat.claude import claude_limits, claude_models
    from agent_bridge.runners import probe_env

    said = await read_claude_plan(resolve_claude_command(settings.claude_bin), env=probe_env(settings))
    models = claude_models(said.get("models") or [])
    return Listed(models, plan=plan_words(claude_limits(said.get("usage")))) if models else None


async def _codex(settings: Any) -> Listed | None:
    from agent_bridge.backends.codex import resolve_codex_command
    from agent_bridge.chat.codex import _labelled_limits, offered_models
    from agent_bridge.one_shot import ask
    from agent_bridge.runners import probe_env

    said = await ask(
        [*resolve_codex_command(settings.codex_bin), "app-server"],
        [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"clientInfo": {"name": "agent-bridge", "version": "1"}, "capabilities": {}}},
         {"jsonrpc": "2.0", "method": "initialized", "params": {}},
         {"jsonrpc": "2.0", "id": 2, "method": "model/list", "params": {}},
         {"jsonrpc": "2.0", "id": 3, "method": "account/rateLimits/read", "params": {}}],
        lambda obj: str(obj["id"]) if obj.get("id") in (2, 3) and "method" not in obj else None, 2,
        env=probe_env(settings))
    models = offered_models(said.get("2", {}).get("result"))
    return Listed(models, plan=plan_words(_labelled_limits(said.get("3", {}).get("result")))) if models else None


async def _agy(settings: Any) -> Listed | None:
    from agent_bridge.backends.agy import NeonRunner
    from agent_bridge.chat.agy import listed_models

    models = listed_models(await NeonRunner(settings)._fetch_live_models())
    return Listed(models) if models else None


async def _keyed(name: str, settings: Any) -> Listed | None:
    """A provider reached with a key (`keyed.PROVIDERS`): the models its list offers that it may run
    (`model_health.offered`: of OpenRouter, free ids priced at 0), its configured one first while it is one of them, in
    the record's order (`by_health`), and the check of which answer started beside it. Of a guarded provider, today's
    free requests as the plan words, read from its key (none when that read fails). A provider set to an address that
    bills by use, unless the owner allowed it (`paid.refusal`), is asked nothing: its key goes nowhere."""
    from agent_bridge import paid
    from agent_bridge.backends import keyed
    from agent_bridge.chat.nvidia import OPENROUTER_DESCRIPTION, MODEL_DESCRIPTION, free_limits, offered_models

    if paid.refusal(name, settings) is not None:
        return None
    provider = keyed.PROVIDERS[name]
    key = keyed.lookup_key(provider, settings)
    if not key:
        return None
    base_url = provider.base_url_in(settings)
    ids = model_health.offered(name, await asyncio.to_thread(model_health.fetch_models, base_url, key))
    if not ids:
        return None
    check(name, base_url, key, settings.state_dir)
    plan = ""
    if provider.guarded:
        with contextlib.suppress(Exception):  # no count read: the column says nothing of it
            plan = plan_words(free_limits(keyed.free_requests(await asyncio.to_thread(keyed.read_key, base_url, key))))
    models = offered_models(provider, provider.model(settings, None), ids, provider.effort(settings, None),
                            OPENROUTER_DESCRIPTION if provider.guarded else MODEL_DESCRIPTION)
    return Listed(models_seen.by_health(settings.state_dir, name, models), plan=plan)


def check(provider: str, base_url: str, key: str, state_dir: Path) -> threading.Thread | None:
    """Starts the check of which of a provider's models answer (`model_health.check`) on a thread of its own, when its
    record's last check is `CHECK_EVERY` old or there is none, and none runs in this process (`CHECKS`). Nothing waits
    for it: it keeps what it finds in the record, which the picker reads each time it is opened (`by_health`). The
    thread does not hold up abc's exit, and the check stops asking after `CHECK_FOR` seconds. Gives the thread, or
    None when none was started."""
    at, running = model_health.checked_at(state_dir, provider), CHECKS.get(provider)
    if (running is not None and running.is_alive()) or (at is not None and 0 <= time.time() - at < CHECK_EVERY):
        return None
    until = time.monotonic() + CHECK_FOR

    def run() -> None:
        with contextlib.suppress(Exception):  # an address that counts as paid, a list that cannot be read: next time
            model_health.check(provider, base_url, key, state_dir, until=until)

    CHECKS[provider] = thread = threading.Thread(target=run, name=f"abc-{provider}-check", daemon=True)
    thread.start()
    return thread


_READERS: dict[str, Callable[[Any], Awaitable[Listed | None]]] = {
    "claude": _claude, "codex": _codex, "agy": _agy, "nvidia": functools.partial(_keyed, "nvidia"),
    "openrouter": functools.partial(_keyed, "openrouter")}


def version(text: str | None) -> str | None:
    found = re.search(r"\d+\.\d+\.\d+", text or "")
    return found[0] if found else None


def newer(latest: str, have: str) -> bool:
    return [int(part) for part in latest.split(".")] > [int(part) for part in have.split(".")]


async def installed(agent: str, settings: Any) -> str | None:
    """The version of `agent`'s CLI on this PC, or None."""
    from agent_bridge.runners import _check_cli_health, probe_env

    try:
        return version((await _check_cli_health(command(agent, settings), env=probe_env(settings)))[1])
    except Exception:  # noqa: BLE001
        return None


def command(agent: str, settings: Any) -> list[str]:
    from agent_bridge.backends.claude import resolve_claude_command
    from agent_bridge.backends.codex import resolve_codex_command

    return resolve_claude_command(settings.claude_bin) if agent == "claude" else resolve_codex_command(
        settings.codex_bin)


def latest(agent: str, *, timeout: float = 10.0) -> str | None:
    """npm's `latest` version of `agent`'s CLI. Raises on any failure."""
    import urllib.request

    request = urllib.request.Request(TAGS_URL.format(package=PACKAGES[agent]),
                                     headers={"Accept": "application/json", "User-Agent": "abc"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(TAGS_MAX_BYTES + 1)
    tag = json.loads(body).get("latest") if len(body) <= TAGS_MAX_BYTES else None
    return version(tag) if isinstance(tag, str) and re.fullmatch(r"\d+\.\d+\.\d+", tag) else None


def _named(names: Sequence[str]) -> str:
    shown = ", ".join(names[:NAMED_MOST])
    return f"{shown} and {len(names) - NAMED_MOST} more" if len(names) > NAMED_MOST else shown


class Refresher:
    """One window's. `run` goes on until it is cancelled; `say` draws one notice. `outdated` is what `/update` takes."""

    def __init__(self, state_dir: Path, settings: Any, agents: Sequence[str], *, check_versions: bool = True,
                 read: Callable[[str, Any], Awaitable[Listed | None]] = read,
                 installed: Callable[[str, Any], Awaitable[str | None]] = installed,
                 latest: Callable[[str], str | None] = latest, first_after: float = FIRST_AFTER,
                 rest_after: float = REST_AFTER, every: float = EVERY, clock: Callable[[], float] = time.time,
                 scores_from: Callable[[str], list[dict[str, Any]]] | None = None) -> None:
        self.state_dir, self.settings, self.agents = Path(state_dir), settings, tuple(agents)
        self.check_versions = check_versions
        self._read, self._installed, self._latest = read, installed, latest
        self.first_after, self.rest_after, self.every, self.clock = first_after, rest_after, every, clock
        self.outdated: tuple[Outdated, ...] = ()
        self._said: set[Outdated] = set()
        self._scores = scores_from  # None: the public scores held are not read again
        self._rest: asyncio.Task[None] | None = None  # every agent asked once, the versions and the scores too

    async def run(self, say: Callable[[str], Awaitable[None]], own: Callable[[], str],
                  always: Callable[[], bool] = lambda: False) -> None:
        try:
            await asyncio.sleep(self.first_after)
            if self._rest is None:  # the agent the window is on first; the rest when needed, or a while later
                for line in await self.once(own(), always(), only=own()):
                    await say(line)
                await asyncio.sleep(self.rest_after)
            await self.rest(say, own, always, wait=None)
            while True:
                await asyncio.sleep(self.every)
                for line in await self.once(own(), always()):
                    await say(line)
        finally:  # the window is closing: a round of the rest still out goes with it
            if self._rest is not None:
                self._rest.cancel()

    async def rest(self, say: Callable[[str], Awaitable[None]], own: Callable[[], str],
                   always: Callable[[], bool] = lambda: False, *, wait: float | None = 0.0) -> bool:
        """The round the first one left for later, for every agent with the scores, asked once, the first time
        something needs it; its lines are said as a round's are. Waits for it at most `wait` seconds, or, None, until
        it is done; it goes on after. True when it was waited for."""
        if self._rest is None:
            async def asked() -> None:
                for line in await self.once(own(), always()):
                    await say(line)

            self._rest = asyncio.ensure_future(asked())
        if wait == 0 or self._rest.done():
            return False
        await asyncio.wait([self._rest], timeout=wait)
        return True

    async def once(self, own: str = "", always: bool = False, only: str | None = None) -> list[str]:
        """One round for every agent, or, `only`, the list of that one alone, with no scores and no word of jobs that
        go elsewhere, which wait for a round of all; the CLIs' versions are looked up either way."""
        agents = (only,) if only else self.agents
        lists, versions, _ = await asyncio.gather(self._lists(own, agents), self._versions(always),
                                                  self._new_scores() if not only else asyncio.sleep(0),
                                                  return_exceptions=True)
        return [*(lists if isinstance(lists, list) else ()), *(() if only else self._moved()),
                *(versions if isinstance(versions, list) else ())]

    async def _new_scores(self) -> None:
        if self.check_versions and self._scores is not None:
            await asyncio.to_thread(scores.refresh, self.state_dir, now=self.clock(), get=self._scores)

    def _moved(self) -> list[str]:
        """The kinds of job whose model changed since the last look, with a newer list or newer scores; none at the
        first look. Kept beside the lists, so a second window does not say it again."""
        path = self.state_dir / "chat" / "picks.json"
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            before = None
        now = {kind: pick.spoken(c.label, c.effort)
               for kind, c in pick.leaders(self.state_dir, classify_quota_pool, self.agents).items()}
        if now and now != before:
            models_seen.write_json(path, now)
        if not isinstance(before, dict):
            return []
        by_change: dict[tuple[str, str], list[str]] = {}
        for kind, name in now.items():
            if before.get(kind) not in (None, name) and not pick.fixed(self.state_dir, kind):
                by_change.setdefault((name, str(before[kind])), []).append(kind)
        return [MOVED.format(kinds=", ".join(kinds), new=new, old=old) for (new, old), kinds in by_change.items()]

    async def _lists(self, own: str, agents: Sequence[str]) -> list[str]:
        now = self.clock()
        due = [a for a in agents if not 0 <= now - models_seen.listed_at(self.state_dir, a) < SHARED_FOR]
        found = await asyncio.gather(*(self._read(agent, self.settings) for agent in due))
        lines = []
        for agent, listed in zip(due, found):
            if listed is None or not listed.models:
                continue
            new, gone = models_seen.refreshed(self.state_dir, agent, listed.models, listed.efforts, plan=listed.plan,
                                             now=now)
            name = PLANS.get(agent, agent)
            if new:
                here = " " + HERE.format(it="it" if len(new) == 1 else "them") if agent == own else ""
                lines.append(NEW.format(agent=name, names=_named(new)) + "." + here)
            if gone:
                lines.append(GONE.format(agent=name, names=_named(gone)) + ".")
        return lines

    async def _versions(self, always: bool) -> list[str]:
        if not self.check_versions:
            return []
        agents = [agent for agent in self.agents if agent in PACKAGES]
        path, now = self.state_dir / "chat" / "versions.json", self.clock()
        try:
            kept: Mapping[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            at = float(kept["at"])
            tags = dict(kept["latest"]) if 0 <= now - at < VERSIONS_FOR else None
        except (OSError, ValueError, KeyError, TypeError):
            tags = None
        if tags is None:
            tags, at = {}, now
        missing = [agent for agent in agents if tags.get(agent) is None]  # not found within the day: all at once
        have_and_latest = await asyncio.gather(*(self._installed(a, self.settings) for a in agents),
                                               *(asyncio.to_thread(self._latest, a) for a in missing),
                                               return_exceptions=True)
        have = {a: None if isinstance(v, BaseException) else v for a, v in zip(agents, have_and_latest)}
        if missing:
            for agent, tag in zip(missing, have_and_latest[len(agents):]):
                tags[agent] = None if isinstance(tag, BaseException) else tag  # no network: asked at the next round
            if any(tags.values()):
                models_seen.write_json(path, {"at": at, "latest": tags})
        self.outdated = tuple(Outdated(a, have[a], tags[a]) for a in agents  # type: ignore[arg-type]
                              if have.get(a) and version(str(tags.get(a))) and newer(tags[a], have[a]))
        unsaid = [one for one in self.outdated if one not in self._said]
        self._said.update(unsaid)
        if not unsaid:
            return []
        words = " ".join(OUTDATED.format(agent=TOOLS[o.agent], latest=o.latest, have=o.have)
                         for o in unsaid)
        one = len(unsaid) == 1
        return [f"{words} " + (QUEUED.format(it="It is" if one else "They are") if always else
                               HOW.format(it="it" if one else "them"))]

"""A provider reached with a key of its own, run by an isolated Codex CLI on the provider's Responses API: the `nvidia`
and `openrouter` backends.

Each provider is one `KeyedProvider` value in `PROVIDERS`; the runner (`KeyedRunner`) and the adapter (`KeyedAdapter`)
are the same for all. A third is one more value here, its settings in `config.Settings` (`default_<name>_model`,
`default_<name>_effort`, `<name>_codex_home`), its adapter in `registry.py`, and its name where the backends are listed
by hand (`pick.AGENTS`, `model_names.BACKENDS`). `model_health`, `paid` and `runners` read this table.

The key is read from the process environment only. It goes to the job's Codex as the provider's `env_key`, is kept out
of Codex's shell (`shell_environment_policy.exclude`) and out of every other job and probe (`runners.job_env`,
`runners.probe_env`).

A guarded provider (`guarded=True`: OpenRouter) bills by use. Its backend runs free models only, and three locks stand
between a job and a paid call, each enough by itself. Two are here, checked before Codex starts and before the model
check's first request (`guard`, `model_health.check`):

- Lock 1 is the provider's own: the owner set the key's credit limit to 0.
- Lock 2, the key (`key_refusal`): `GET <base>/key` must say the key's `limit` is exactly the number 0. Unlimited
  (null), any other number, a missing field, a read that fails: no job starts. Asked again for every job.
- Lock 3, the model (`model_refusal`): its id ends in `:free`, is not a moving `~` alias, and each entry the price
  list (`GET <base>/models`, read at most `PRICES_TTL` seconds before) has for it gives `prompt` and `completion`,
  and every price it gives, nested ones too, reads as 0 (`_free_pricing`).

A guarded provider's address and key variable are fixed here, not settings, so the key goes nowhere else. Web search
is off for every provider. Codex has no setting that sends extra fields in a request's body, so no price cap goes
with the request. `OPENROUTER_API_KEY`, the owner's key with credits, is never read and reaches no job
(`NEVER_HANDED`); the paid route is not built, and `"paid": ["openrouter"]` in abc's settings file changes nothing."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_bridge.backends import model_health
from agent_bridge.backends.base import (
    BackendAdapter,
    BackendDefaults,
    Capabilities,
    QuotaPoolSpec,
    cli_health,
    unhealthy_payload,
)
from agent_bridge.backends.codex import (
    _describe_codex_event,
    _redact_text,
    bridge_env_flags,
    build_codex_args,
    resolve_codex_command,
    run_codex_turn,
)
from agent_bridge.nesting import DISCORD_TOKEN_ENV
from agent_bridge.status_text import MODEL_FACTS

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

KEY_ENV_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
DEFAULT_MODEL_TOKENS: frozenset[str] = frozenset({"default", "auto", "latest", "inherit", "cli"})
# never read for a provider, and left out of every job and probe whatever the settings say
NEVER_HANDED = ("OPENROUTER_API_KEY", DISCORD_TOKEN_ENV)
FALLBACK_MIN_REMAINING_SECONDS = 8.0  # time a job must have left to run once more on another model
REFRESH_SECONDS = 45.0  # `backends(refresh_models=True)`: the model check stops asking after this, the reads included
KEY_TIMEOUT = 5.0  # seconds for `GET <base>/key`
KEY_MAX_BYTES = 64 * 1024
PRICES_TTL = 300.0  # seconds a guarded provider's price list is kept in this process
PRICES_TIMEOUT = 10.0  # for each step of `GET <base>/models`: OpenRouter's is about 900 KB


@dataclass(frozen=True)
class KeyedProvider:
    """One provider reached with a key. NVIDIA's address and key variable may be set (`<name>_base_url`,
    `<name>_key_env` in `Settings`); a guarded provider's never are."""

    name: str  # the backend's name, and the provider's in Codex's config and in the model record
    label: str  # as lines name it
    base_url: str
    key_env: str
    default_model: str
    default_effort: EffortLevel | None
    codex_home: str  # the folder in the home folder that is the jobs' own `CODEX_HOME`
    aliases: tuple[str, ...] = ()
    family_names: frozenset[str] = frozenset()  # names people use for the provider's models that are no model's id
    guarded: bool = False  # bills by use: free models only, behind locks 2 and 3
    check_at_once: int = model_health.CHECK_AT_ONCE  # requests of the model check at a time
    dashboard_order: int = 100
    quota_display_order: int = 100
    no_reading_reason: str | None = None

    def base_url_in(self, settings: Settings | None) -> str:
        if self.guarded or settings is None:
            return self.base_url
        return str(getattr(settings, f"{self.name}_base_url", None) or self.base_url)

    def key_env_in(self, settings: Settings | None) -> str:
        if self.guarded or settings is None:
            return self.key_env
        return validate_key_env(self, getattr(settings, f"{self.name}_key_env", None) or self.key_env)

    def codex_home_in(self, settings: Settings) -> Path:
        configured = getattr(settings, f"{self.name}_codex_home", None)
        return Path(configured).expanduser() if configured else Path.home() / self.codex_home

    def names_a_model(self, requested: str | None) -> bool:
        """False for no model, a word for the default (default/auto/latest/inherit/cli) and the family's name
        alone."""
        raw = (requested or "").strip().lower()
        return bool(raw) and raw not in DEFAULT_MODEL_TOKENS and raw not in self.family_names

    def model(self, settings: Settings | None, requested: str | None) -> str:
        """Always a concrete model id: a word for the default, and the family's name alone, give the configured
        default."""
        raw = (requested or "").strip()
        if self.names_a_model(raw):
            return raw
        configured = (getattr(settings, f"default_{self.name}_model", None) if settings is not None
                      else self.default_model) or ""
        cleaned = configured.strip()
        return cleaned if cleaned and cleaned.lower() not in DEFAULT_MODEL_TOKENS else self.default_model

    def effort(self, settings: Settings | None, requested: str | None) -> str | None:
        """The effort asked for, else the configured one; none when neither is set: no effort is made up."""
        if requested and requested.strip():
            return requested.strip().lower()
        return getattr(settings, f"default_{self.name}_effort", None) if settings is not None else self.default_effort


NVIDIA = KeyedProvider(
    name="nvidia",
    label="NVIDIA",
    base_url="https://integrate.api.nvidia.com/v1",
    key_env="NVIDIA_API_KEY",
    default_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
    default_effort="high",
    codex_home=".codex-nvidia",
    aliases=("nemotron", "nim"),
    family_names=frozenset({"nemotron", "nvidia", "nim"}),
    dashboard_order=40,
    quota_display_order=50,
    no_reading_reason="rate-limited free tier (no quota read-out)",
)
OPENROUTER = KeyedProvider(
    name="openrouter",
    label="OpenRouter",
    base_url="https://openrouter.ai/api/v1",
    key_env="OPENROUTER_API_KEY_FREE",
    default_model="z-ai/glm-5.3:free",
    default_effort=None,
    codex_home=".codex-openrouter",
    family_names=frozenset({"openrouter", "free"}),
    guarded=True,
    check_at_once=2,  # 20 requests a minute on the free tier, and a job makes several
    dashboard_order=45,
    quota_display_order=55,
)
PROVIDERS: dict[str, KeyedProvider] = {provider.name: provider for provider in (NVIDIA, OPENROUTER)}


# --- The key ---


def reserved_key_envs(provider: KeyedProvider) -> list[str]:
    """The names `provider`'s key variable may never be: another provider's key variable, and `NEVER_HANDED`."""
    return [*(p.key_env for p in PROVIDERS.values() if p.name != provider.name), *NEVER_HANDED]


def validate_key_env(provider: KeyedProvider, value: str) -> str:
    """A key variable's name as configured, checked without ever echoing a value that is not a name. Another
    provider's key variable, or a name in `NEVER_HANDED`, is refused, in any case (names are one on Windows): else
    that key would be read for this provider and sent to its address."""
    setting = f"AGENT_BRIDGE_{provider.name.upper()}_KEY_ENV"
    if not isinstance(value, str) or KEY_ENV_RE.fullmatch(value) is None:
        raise ValueError(
            f"Invalid {setting}: must be an environment variable name "
            "matching ^[A-Za-z_][A-Za-z0-9_]*$ (not an API key value)."
        )
    reserved = reserved_key_envs(provider)
    if value.upper() in {name.upper() for name in reserved}:
        raise ValueError(
            f"Invalid {setting}: it may not name {' or '.join(reserved)}, which hold other keys: "
            f"{provider.label} would be sent a key that is not its own."
        )
    return value


def env_name_matches(candidate: str, target: str, *, case_insensitive: bool | None = None) -> bool:
    """Compare two environment variable names, case-insensitively on Windows."""
    ci = (os.name == "nt") if case_insensitive is None else case_insensitive
    return candidate.upper() == target.upper() if ci else candidate == target


def strip_env_var(env: dict[str, str], name: str, *, case_insensitive: bool | None = None) -> list[str]:
    """Remove every entry matching `name` from `env` (case-insensitively on Windows)."""
    removed = [key for key in list(env) if env_name_matches(key, name, case_insensitive=case_insensitive)]
    for key in removed:
        env.pop(key, None)
    return removed


def lookup_key(provider: KeyedProvider, settings: Settings | None, *,
               environ: Mapping[str, str] | None = None) -> str | None:
    """The provider's key from the process environment only (never the registry), or None when unset or empty.
    Only the value under the provider's own name is fetched: another provider's key variable, or a name in
    `NEVER_HANDED`, gives None however the settings were made (`validate_key_env` refuses it where they are read)."""
    try:
        key_env = provider.key_env_in(settings)
    except ValueError:
        return None
    if key_env.upper() in {name.upper() for name in reserved_key_envs(provider)}:  # a guarded provider's fixed one too
        return None
    source = os.environ if environ is None else environ
    for k in list(source):
        if env_name_matches(k, key_env):
            cleaned = source[k].strip()
            return cleaned if cleaned else None
    return None


def configured_key_env(provider: KeyedProvider) -> str:
    """The key variable the environment names (`AGENT_BRIDGE_<NAME>_KEY_ENV`), else the provider's own; a guarded
    provider's is fixed."""
    raw = None if provider.guarded else os.environ.get(f"AGENT_BRIDGE_{provider.name.upper()}_KEY_ENV")
    if raw:
        try:
            return validate_key_env(provider, raw)
        except ValueError:
            return provider.key_env
    return provider.key_env


def key_names(settings: Settings | None) -> list[str]:
    """Every provider's key variable, as the settings and the environment name it, and `NEVER_HANDED`: what no job of
    another backend, and no probe, is given."""
    names: list[str] = []
    for provider in PROVIDERS.values():
        own: list[str] = []
        if settings is not None:
            try:
                own.append(provider.key_env_in(settings))
            except ValueError:  # a name refused: what it names is withheld as another's key or `NEVER_HANDED`
                pass
        if not provider.guarded:
            raw = os.environ.get(f"AGENT_BRIDGE_{provider.name.upper()}_KEY_ENV")
            if raw:
                try:
                    own.append(validate_key_env(provider, raw))
                except ValueError:
                    pass
        names.extend(own or [provider.key_env])
    return [*dict.fromkeys(names), *NEVER_HANDED]


def without_keys(env: Mapping[str, str], settings: Settings | None = None) -> dict[str, str]:
    """`env` with no provider's key in it (`key_names`): what a CLI asked for its version, or updated, is given."""
    out = dict(env)
    for name in key_names(settings):
        strip_env_var(out, name)
    return out


def session_withheld(own_key: str | None = None) -> list[str]:
    """The key variables no session of abc's is handed: every guarded provider's (a model's shell could spend with it
    and no lock of the bridge's stands in the way) and `NEVER_HANDED`, but `own_key`, the one its own route's Codex
    needs."""
    names = [*(p.key_env for p in PROVIDERS.values() if p.guarded), *NEVER_HANDED]
    return [name for name in names if own_key is None or not env_name_matches(name, own_key)]


def missing_key_error(provider: KeyedProvider, key_env: str) -> str:
    return (
        f"{provider.label} API key is missing: environment variable {key_env} is not set. "
        "Set it in the host environment and restart the host."
    )


def auth_guidance(provider: KeyedProvider, key_env: str) -> str:
    return (
        f"{provider.label} authentication failed. Ensure environment variable {key_env} holds a valid "
        f"{provider.label} API key in the host environment, restart the host if it was just set, and retry."
    )


# --- Codex's command line ---


def config_flags(provider: KeyedProvider, *, base_url: str, key_env: str, is_windows: bool | None = None) -> list[str]:
    """The `-c` provider, tool, sandbox, and shell-env flags for every Codex launch on `provider`."""
    validated_key_env = validate_key_env(provider, key_env)
    win = (sys.platform == "win32") if is_windows is None else is_windows
    name = provider.name
    flags: list[str] = [
        "-c",
        f"model_providers.{name}.name={json.dumps(provider.label)}",
        "-c",
        f"model_providers.{name}.base_url={json.dumps(base_url)}",
        "-c",
        f"model_providers.{name}.env_key={json.dumps(validated_key_env)}",
        "-c",
        f'model_providers.{name}.wire_api="responses"',
        "-c",
        f"model_provider={json.dumps(name)}",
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


def provider_flags(provider: KeyedProvider, settings: Settings | None, model: str, *,
                   is_windows: bool | None = None) -> list[str]:
    """`config_flags` at the address and key variable the settings give, and for a guarded provider Codex's review
    on `model`, never on Codex's own review model: what every Codex on `provider` is started with, a job's and abc's."""
    flags = config_flags(provider, base_url=provider.base_url_in(settings), key_env=provider.key_env_in(settings),
                         is_windows=is_windows)
    if provider.guarded:
        flags.extend(["-c", f"review_model={json.dumps(model)}"])
    return flags


def build_args(
    provider: KeyedProvider,
    request: RunRequest,
    *,
    base: list[str],
    settings: Settings | None = None,
    effective_model: str | None = None,
    effective_effort: str | None = None,
    is_windows: bool | None = None,
) -> tuple[list[str], bool]:
    """Codex argv for `provider` on all launch forms (new run, resume, built-in review). A guarded provider's review
    runs on the job's model too, never on Codex's own review model."""
    model = provider.model(settings, effective_model)
    flags = provider_flags(provider, settings, model, is_windows=is_windows)
    if settings is not None:
        # The provider's home's own config may name the bridge's server too: hand it the state folder as Codex jobs do.
        flags.extend(bridge_env_flags(settings.codex_bridge_env, provider.codex_home_in(settings)))
    return build_codex_args(
        request,
        base=base,
        effective_model=model,
        effective_effort=effective_effort,
        extra_config_flags=flags,
        allow_fast=False,
    )


def build_env(
    provider: KeyedProvider,
    settings: Settings,
    request: RunRequest,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The job's environment: its own `CODEX_HOME`, its own key, and no other provider's."""
    from agent_bridge.runners import job_env

    key_env = provider.key_env_in(settings)
    key_value = lookup_key(provider, settings, environ=environ)
    if key_value is None:
        raise RuntimeError(missing_key_error(provider, key_env))

    env = job_env(settings, request, cli="codex", own_key=key_env, base=environ)
    strip_env_var(env, key_env)
    env[key_env] = key_value

    codex_home = provider.codex_home_in(settings)
    codex_home.mkdir(parents=True, exist_ok=True)
    strip_env_var(env, "CODEX_HOME")
    env["CODEX_HOME"] = str(codex_home)
    return env


# --- Locks 2 and 3 ---

_PRICES: dict[str, tuple[float, list[dict[str, Any]]]] = {}  # price lists by address: when read, and the entries


class Unreadable(ValueError):
    """An answer that came but cannot be used; its words are the bridge's own."""


def _get_json(url: str, key: str, *, max_bytes: int, timeout: float) -> Any:
    """`GET url` with `key`, no redirect followed, the body bounded. Raises on any failure; nothing it raises holds
    the key."""
    if not url.lower().startswith(("https://", "http://")):
        raise Unreadable("the address is not http or https")
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.build_opener(model_health.NoRedirect).open(request, timeout=timeout) as response:
        body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise Unreadable("the answer is too large")
    try:
        return json.loads(body)
    except ValueError:
        raise Unreadable("the answer is not JSON") from None


def _failed(exc: Exception) -> str:
    """A failed read in words that hold no key: only the status, or the bridge's own words, or the kind of error."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, Unreadable):
        return str(exc)
    return type(exc).__name__


def read_key(base_url: str, key: str) -> dict[str, Any]:
    """What `GET <base>/key` says of the key: its `data`. Raises on any failure."""
    answer = _get_json(base_url.rstrip("/") + "/key", key, max_bytes=KEY_MAX_BYTES, timeout=KEY_TIMEOUT)
    data = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, dict):
        raise Unreadable("the answer has no data")
    return data


def key_refusal(provider: KeyedProvider, data: Mapping[str, Any]) -> str | None:
    """Lock 2: why no job may start on this key, or None when its credit limit is exactly 0."""
    limit = data.get("limit", ...)
    if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit == 0:
        return None
    if limit is ...:
        said = "does not say its credit limit"
    elif limit is None:
        said = "has no credit limit (unlimited)"
    else:
        said = f"has a credit limit of {json.dumps(limit)[:40]}, not 0"
    return f"The {provider.label} key in {provider.key_env} {said}: no job starts on it, so no credit can be spent."


def free_requests(data: Mapping[str, Any]) -> dict[str, int] | None:
    """Today's free requests, used and left, as `GET <base>/key` gives them; None when it does not."""
    raw = data.get("free_model_daily_requests")
    if not isinstance(raw, Mapping):
        return None
    out = {k: int(v) for k in ("used", "limit", "remaining") if isinstance(v := raw.get(k), (int, float))
           and not isinstance(v, bool) and math.isfinite(v)}
    return out or None


def free_requests_out(data: Mapping[str, Any]) -> bool:
    """Whether `GET <base>/key` says today's free requests are all used: none left, or as many used as allowed."""
    counts = free_requests(data) or {}
    if "remaining" in counts:
        return counts["remaining"] <= 0
    return "used" in counts and "limit" in counts and counts["used"] >= counts["limit"]


def free_id(model: str) -> bool:
    """A model id of the free kind: it ends in `:free` and is not a moving `~` alias."""
    return model.endswith(":free") and not model.startswith("~")


def _reads_zero(value: Any) -> bool:
    """A number, or a number in text, that is 0."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        try:
            return float(value.strip()) == 0
        except ValueError:
            return False
    return False


def _all_zero(value: Any) -> bool:
    """Every price in `value`, nested ones too, reads as 0 (`_reads_zero`)."""
    if isinstance(value, Mapping):
        return all(_all_zero(v) for v in value.values())
    if isinstance(value, list):
        return all(_all_zero(v) for v in value)
    return _reads_zero(value)


def _free_pricing(pricing: Any) -> bool:
    """An entry's `pricing` that says the model is free: `prompt` and `completion` both there and 0, and every other
    price there, nested ones too, 0. One that is missing, not an object or empty is not."""
    return (isinstance(pricing, Mapping) and all(_reads_zero(pricing.get(main)) for main in ("prompt", "completion"))
            and _all_zero(pricing))


def price_list(base_url: str, key: str) -> list[dict[str, Any]]:
    """The entries of `GET <base>/models`, the prices in each, read again after `PRICES_TTL` seconds. Raises on a
    list that cannot be read."""
    held = _PRICES.get(base_url)
    if held is not None and 0 <= time.monotonic() - held[0] < PRICES_TTL:
        return held[1]
    answer = _get_json(base_url.rstrip("/") + "/models", key, max_bytes=model_health.MODELS_MAX_BYTES,
                       timeout=PRICES_TIMEOUT)
    data = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, list):
        raise Unreadable("the price list has no data")
    entries = [entry for entry in data if isinstance(entry, dict)]
    _PRICES[base_url] = (time.monotonic(), entries)
    return entries


def model_refusal(provider: KeyedProvider, model: str, entries: list[dict[str, Any]]) -> str | None:
    """Lock 3: why `model` may not run, or None when its id is a free one and every entry the price list has for it
    says it is free (`_free_pricing`)."""
    if not free_id(model):
        return (f"{model} is not a free {provider.label} model: the {provider.name} backend runs only ids that end "
                "in :free (and no ~ alias).")
    listed = [e for e in entries if e.get("id") == model]
    if not listed:
        return f"{model} is not in {provider.label}'s price list."
    if not all(_free_pricing(entry.get("pricing")) for entry in listed):
        return f"{provider.label}'s price list does not say 0 for every price of {model}."
    return None


def paid_not_built(provider: KeyedProvider) -> str:
    return (f'The {provider.name} backend runs free models only: "paid": ["{provider.name}"] in abc\'s settings file '
            "changes nothing here.")


def guard(provider: KeyedProvider, base_url: str, key: str, model: str) -> tuple[str, str, str] | None:
    """Locks 2 and 3 for a job on `model`, the id first (no request), then the key, then the price list: the
    `(failure_reason, error, retry_guidance)` of the first that refuses, or None. Blocks: run it on a thread."""
    paid = paid_not_built(provider)
    if not free_id(model):
        return ("model_unavailable", model_refusal(provider, model, []) or "",
                f"Name a free model (backends(refresh_models=True) checks which work) or none for the default. {paid}")
    try:
        data = read_key(base_url, key)
    except Exception as exc:  # noqa: BLE001 - every failure refuses
        reason = "auth_error" if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403) else (
            "transient_service")
        return (reason, f"{provider.label}'s key check (GET /key) failed ({_failed(exc)}): no job starts until it "
                f"says the key's credit limit is 0.",
                f"Retry shortly; if it goes on, check that {provider.key_env} holds a valid {provider.label} key.")
    refused = key_refusal(provider, data)
    if refused:
        return ("auth_error", refused,
                f"Set the key's credit limit to 0 at {provider.label}, or put a key whose limit is 0 in "
                f"{provider.key_env}, and restart the host. {paid}")
    try:
        entries = price_list(base_url, key)
    except Exception as exc:  # noqa: BLE001 - every failure refuses
        return ("transient_service", f"{provider.label}'s price list (GET /models) could not be read "
                f"({_failed(exc)}): no job starts until it says the model is free.", "Retry shortly.")
    refused = model_refusal(provider, model, entries)
    if refused:
        return ("model_unavailable", refused,
                f"Name a free model (backends(refresh_models=True) checks which work) or none for the default. {paid}")
    return None


def eligible(provider: str, model: str) -> bool:
    """Whether a provider may run `model` at all: any id, or on a guarded provider a free one (`free_id`)."""
    spec = PROVIDERS.get(provider)
    return spec is None or not spec.guarded or free_id(model)


def named_refusal(state_dir: Path, provider: KeyedProvider, model: str) -> str | None:
    """Why a model named for abc's jobs (`abc agent --model`, `/jobs`) may not take them, before anything is asked:
    of a guarded provider an id that is not a free one (lock 3's shape; the key and the price are checked as each job
    starts), else one the record says, not long ago, is down or not on the API (`model_health.refusal`)."""
    if provider.guarded and not free_id(model):
        return model_refusal(provider, model, [])
    return model_health.refusal(state_dir, provider.name, model)


def named_model(provider: KeyedProvider, state_dir: Path, asked: str, *, also: tuple[str, ...] = ()) -> str:
    """The id a job's model name finds (`model_health.match`): "super", "glm 5.3", "Nemotron 3.5 Super"; `also`
    (the configured default) among those it may find. A word for the default is left as asked. Raises ValueError
    when the record says, not long ago, that the model cannot run."""
    if not provider.names_a_model(asked):
        return asked
    model = model_health.match(state_dir, provider.name, asked, also=also)
    refused = model_health.refusal(state_dir, provider.name, model)
    if refused:
        raise ValueError(refused)
    return model


# --- The runner ---


class KeyedRunner:
    """Runs a job's turn on a provider's hosted Responses API through an isolated Codex CLI."""

    def __init__(self, settings: Settings, provider: KeyedProvider) -> None:
        self._settings = settings
        self.provider = provider

    def resolve_command(self) -> list[str]:
        return resolve_codex_command(self._settings.codex_bin)

    async def check_health(self) -> dict[str, Any]:
        return await cli_health(self)

    def build_args(
        self,
        request: RunRequest,
        *,
        effective_model: str | None,
        effective_effort: str | None,
    ) -> tuple[list[str], bool]:
        return build_args(
            self.provider,
            request,
            base=self.resolve_command(),
            settings=self._settings,
            effective_model=effective_model,
            effective_effort=effective_effort,
        )

    def build_env(self, request: RunRequest) -> dict[str, str]:
        return build_env(self.provider, self._settings, request)

    def _refused(self, request: RunRequest, model: str, effort: str | None, notice: str | None,
                 reason: str, error: str, guidance: str) -> RunResult:
        """A job refused before anything started or was sent."""
        from agent_bridge.models import RunResult

        return RunResult(
            status="failed",
            session_id=request.session_id,
            model=model,
            effort=effort,
            model_notice=notice,
            effective_cwd=request.cwd,
            worktree_path=request.worktree_path,
            worktree_branch=request.worktree_branch,
            worktree_commit=request.worktree_commit,
            duration_seconds=0.0,
            usage_status="missing",
            error=error,
            failure_reason=reason,
            provider_state="stopped",
            retry_guidance=guidance,
            provider_invoked=False,
        )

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
        import asyncio

        provider = self.provider
        model = provider.model(self._settings, effective_model)
        key_env = provider.key_env_in(self._settings)
        key_value = lookup_key(provider, self._settings)
        if key_value is None:
            if on_model:
                on_model(model, "requested")
            return self._refused(request, model, effective_effort, model_notice, "auth_error",
                                 missing_key_error(provider, key_env), auth_guidance(provider, key_env))
        if provider.guarded:
            if on_activity:
                on_activity(f"checking the {provider.label} key and the model's price")
            refused = await asyncio.to_thread(guard, provider, provider.base_url_in(self._settings), key_value,
                                              model)
            if refused is not None:
                if on_model:
                    on_model(model, "requested")
                return self._refused(request, model, effective_effort, model_notice, *refused)

        def _post_classify(
            status: JobStatus,
            reason: str,
            pstate: ProviderState,
            guidance: str,
        ) -> tuple[JobStatus, str, ProviderState, str]:
            if reason == "auth_error":
                return status, reason, pstate, auth_guidance(provider, key_env)
            return status, reason, pstate, guidance

        result = await run_codex_turn(
            request,
            settings=self._settings,
            backend=provider.name,
            cli_label=provider.label,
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
        self._learn(model, result)
        return result

    def _learn(self, model: str, result: RunResult) -> None:
        """Keeps what a run says of its model (`model_health.note`), and gives a model the provider refused the
        guidance that says why and names the models known to work."""
        state_dir, name = self._settings.state_dir, self.provider.name
        if result.status == "completed":
            model_health.note(state_dir, name, model, model_health.WORKS, "a job completed")
        elif result.failure_reason == "model_unavailable":
            refused = _refused_as(result)
            if refused is not None:
                model_health.note(state_dir, name, model, *refused)
            result.retry_guidance = model_health.unavailable(state_dir, name, model, refused[0] if refused else None)

    async def _check(self, key: str, deadline: float, on_activity: OnActivityCallback | None, why: str) -> None:
        """The check of which of the provider's models answer (`model_health.check`), on a thread and within the
        job's deadline, said as an activity line that starts with `why`. One that fails leaves the record as it was."""
        import asyncio
        import contextlib

        if on_activity:
            on_activity(f"{why}; checking which {self.provider.label} models answer")
        with contextlib.suppress(Exception):
            await asyncio.to_thread(model_health.check, self.provider.name, self.provider.base_url_in(self._settings),
                                    key, self._settings.state_dir, until=deadline - FALLBACK_MIN_REMAINING_SECONDS)

    async def _account_out(self) -> bool:
        """Whether the provider says the key's own allowance for today is used up, so a 429 was the account's and
        another model would meet it too. Only a provider that counts its free requests (`GET <base>/key`, read by
        the guard of each job) can say; with no such count, or a read that fails, it is not known to be out."""
        import asyncio

        key = lookup_key(self.provider, self._settings)
        if not self.provider.guarded or key is None:
            return False
        try:
            data = await asyncio.to_thread(read_key, self.provider.base_url_in(self._settings), key)
        except Exception:  # noqa: BLE001 - not known to be out
            return False
        return free_requests_out(data)

    async def _next_working(self, refused: str, deadline: float, on_activity: OnActivityCallback | None) -> str | None:
        """The model a job that named none runs on once its default is refused: the first the record says works,
        after a check of the provider's models when it knows none."""
        state_dir, name = self._settings.state_dir, self.provider.name

        def known() -> list[str]:
            return [m for m in model_health.working(state_dir, name, without=(refused,)) if eligible(name, m)]

        found = known()
        key = lookup_key(self.provider, self._settings)
        if not found and key:
            await self._check(key, deadline, on_activity, "default model refused")
            found = known()
        return found[0] if found else None

    async def _named(self, asked: str, deadline: float,
                     on_activity: OnActivityCallback | None) -> tuple[str, str | None]:
        """The id a model named in words ("super", "nemotron super") finds when the provider's models were never
        checked, so the one matcher had nothing to look over (`named_model`): the check runs once, then the matcher
        again. `(id, None)`, or `(the name or id, the line the job fails with)` when nothing matches or the record
        now refuses what does. Anything else is left as asked: an id with "/", a name once a check was made, no key."""
        state_dir, name = self._settings.state_dir, self.provider.name
        key = lookup_key(self.provider, self._settings)
        if ("/" in asked or not self.provider.names_a_model(asked) or not key
                or model_health.checked_at(state_dir, name) is not None):
            return asked, None
        await self._check(key, deadline, on_activity, f"{asked} names no model known yet")
        found = model_health.match(state_dir, name, asked, also=(self.provider.model(self._settings, None),))
        if found == asked and found not in model_health.states(state_dir, name):
            return asked, model_health.unmatched(state_dir, name, asked)
        return found, model_health.refusal(state_dir, name, found)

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
        provider = self.provider
        overall_deadline = deadline if deadline is not None else (time.monotonic() + request.timeout_seconds)
        effective_model = provider.model(self._settings, request.model)
        effective_effort = provider.effort(self._settings, request.effort)
        effective_model, unmatched = await self._named(effective_model, overall_deadline, on_activity)
        if unmatched is not None:  # before Codex starts: nothing is sent
            if on_model:
                on_model(effective_model, "requested")
            return self._refused(request, effective_model, effective_effort, None, "model_unavailable", unmatched,
                                 f"Name one of the models known to work, or none for the default. "
                                 f"backends(refresh_models=True) checks {provider.label}'s models again.")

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

        # Never retry model_unavailable by dropping -m: the provider always needs an explicit model. A job that
        # named no model and whose default the provider refused runs once more on a model known to work, and says
        # so; a model someone named is never swapped, and one the locks refused is not run at all. Refused covers
        # a 429 too: Codex reports a free tier's limit on one model and the account's alike ("429 Too Many
        # Requests", no more), so the default is left only when the provider does not say the account itself is
        # out (`_account_out`). A 429 is still never kept as the model's state.
        rate_limited = result.failure_reason == "quota_exceeded"
        if (
            not provider.names_a_model(request.model)
            and result.status == "failed"
            and result.failure_reason in ("model_unavailable", "quota_exceeded")
            and result.provider_invoked
            # A 429 refuses the model before any work, as model_unavailable does: the same check of progress.
            and runners._can_auto_retry_attempt(request, result, kind="model_unavailable")
            and (overall_deadline - time.monotonic()) > FALLBACK_MIN_REMAINING_SECONDS
            and not (rate_limited and await self._account_out())
        ):
            refused = None if rate_limited else _refused_as(result)
            state = refused[0] if refused else None
            other = await self._next_working(effective_model, overall_deadline, on_activity)
            if other is None:  # said again: a check may have run since
                if not rate_limited:  # a 429's own guidance stands: wait, or another backend
                    result.retry_guidance = model_health.unavailable(self._settings.state_dir, provider.name,
                                                                     effective_model, state)
                return result
            why = (f"was rate-limited at {provider.label} (429)" if rate_limited
                   else model_health.refused_words(provider.name, state))
            notice = f"The default model {effective_model} {why}; this job ran on {other}, a model known to work."
            await runners._maybe_await(on_attempt, runners._make_attempt_summary(1, result, backend=provider.name))
            if on_activity:
                on_activity(f"default model refused; running on {other}")
            second = await self._run_once(
                request,
                effective_model=other,
                effective_effort=effective_effort,
                model_notice=notice,
                deadline=overall_deadline,
                on_session=on_session,
                on_activity=on_activity,
                on_model=on_model,
                on_provider_start=on_provider_start,
            )
            return runners._merge_retry_results(result, second, backend=provider.name)

        # Keep one bounded retry for transient service errors on NEW read-only tasks only.
        if (
            request.mode == "read_only"
            and result.status == "failed"
            and result.failure_reason == "transient_service"
            and runners._can_auto_retry_attempt(request, result, kind="transient")
            and (overall_deadline - time.monotonic()) > runners.TRANSIENT_RETRY_MIN_REMAINING_SECONDS
        ):
            await runners._maybe_await(on_attempt, runners._make_attempt_summary(1, result, backend=provider.name))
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
            return runners._merge_retry_results(result, second, backend=provider.name)

        return result


def _refused_as(result: RunResult) -> tuple[str, str] | None:
    """How the provider refused a run's model (`model_health.verdict`), read from its error."""
    return model_health.verdict(f"{result.error or ''}\n{result.stderr_tail or ''}")


RATE_LIMITED = re.compile(r"rate[\s-]*limited", re.I)  # OpenRouter's "temporarily rate-limited upstream"


# --- The adapter ---


class KeyedAdapter(BackendAdapter):
    """The backend of one provider reached with a key, through an isolated Codex CLI (`codex`)."""

    cli_name = "codex"

    def __init__(self, provider: KeyedProvider) -> None:
        self.provider = provider
        self.name = provider.name
        self.aliases = provider.aliases
        self.dashboard_order = provider.dashboard_order
        facts = MODEL_FACTS.get(provider.name)
        self.capabilities = Capabilities(
            resume=True,
            worktree=True,
            builtin_review=True,
            model_catalog=False,
            fast_tier=False,
            extra_dirs=True,
            extra_dirs_on_resume=False,
            reports_observed_model=facts.reports_observed if facts is not None else False,
            model_encodes_effort=False,
            cumulative_session_usage=False,
            tracks_native_subagents=False,
            strict_session_ownership=True,
        )
        no_reading = provider.no_reading_reason or (
            f"read from {provider.label}'s key with usage(quota=True)" if provider.guarded else None)
        self.quota_pools = (
            QuotaPoolSpec(
                pool=provider.name,
                backend=provider.name,
                label=provider.label,
                dashboard_label=f"{provider.label} free tier",
                no_reading_reason=no_reading,
                quota_view_no_reading=no_reading,
                quota_display_order=provider.quota_display_order,
            ),
        )

    @property
    def has_quota_readout(self) -> bool:
        """A guarded provider's key says how many free requests are left today (`read_quota`); NVIDIA has no
        read-out."""
        return self.provider.guarded

    def defaults(self, settings: Settings) -> BackendDefaults:
        return BackendDefaults(
            model=getattr(settings, f"default_{self.name}_model", None),
            effort=getattr(settings, f"default_{self.name}_effort", None),
            timeout_seconds=settings.default_timeout_seconds,
        )

    def resolve_model_and_effort(
        self,
        settings: Settings,
        requested_model: str | None,
        requested_effort: str | None,
    ) -> tuple[str | None, str | None]:
        return self.provider.model(settings, requested_model), self.provider.effort(settings, requested_effort)

    def extra_dirs_on_resume_error(self) -> str:
        return (
            f"extra_dirs is not supported when resuming an {self.name} session "
            f"(`codex exec resume` does not accept --add-dir). Start a new {self.name} session instead."
        )

    def resolve_command(self, settings: Settings) -> list[str]:
        return resolve_codex_command(settings.codex_bin)

    def describe_event(self, event: dict[str, Any]) -> str | None:
        return _describe_codex_event(event)

    def stream_log_redactor(self, settings: Settings) -> Callable[[str], str] | None:
        # The same redaction `run_codex_turn` applies to replies, errors and stderr for this backend.
        key_value = lookup_key(self.provider, settings)
        if not key_value:
            return None
        secrets = (key_value,)
        return lambda text: _redact_text(text, secrets)

    async def probe_backend(
        self,
        runner: Any,
        settings: Settings,
        *,
        refresh_models: bool = False,
    ) -> dict[str, Any]:
        """Health as for any CLI, the key, and what the record knows of the provider's models
        (`model_health.facts`). `refresh_models` checks the models first, when jobs could run, for `REFRESH_SECONDS`
        at most; on a guarded provider it reads the key too (`free_requests_today`)."""
        import asyncio

        provider = getattr(runner, "provider", self.provider)
        try:
            health = await runner.check_health()
        except Exception as exc:
            health = unhealthy_payload(exc)
        key_env = provider.key_env_in(settings)
        key = lookup_key(provider, settings)
        available = bool(health.get("available")) and key is not None
        error = health.get("error")
        if health.get("healthy") and key is None and not error:
            error = missing_key_error(provider, key_env)
        models: dict[str, Any] = {}
        base_url = provider.base_url_in(settings)
        if refresh_models and available and key:
            until = time.monotonic() + REFRESH_SECONDS
            if provider.guarded:
                try:
                    data = await asyncio.to_thread(read_key, base_url, key)
                    models["free_requests_today"] = free_requests(data)
                    if refused := key_refusal(provider, data):
                        models["key_refused"] = refused
                except Exception as exc:  # noqa: BLE001 - said beside the rest
                    models["key_refused"] = f"the key check (GET /key) failed ({_failed(exc)})"
            try:
                await asyncio.to_thread(model_health.check, provider.name, base_url, key, settings.state_dir,
                                        until=until)
            except Exception as exc:  # noqa: BLE001 - said beside the rest
                models["models_check_error"] = _redact_text(str(exc), (key,))
        models.update(model_health.facts(settings.state_dir, provider.name))
        default = provider.model(settings, None)
        refused = (model_refusal(provider, default, []) if provider.guarded and not free_id(default) else
                   model_health.refusal(settings.state_dir, provider.name, default))
        if refused:
            models["default_model_refused"] = refused
        return {
            "backend": provider.name,
            "cli": "codex",
            "quota_pool": provider.name,
            "default_model": getattr(settings, f"default_{provider.name}_model", None),
            "default_effort": getattr(settings, f"default_{provider.name}_effort", None),
            "key_env": key_env,
            "key_present": key is not None,
            **health,
            "available": available,
            "error": error,
            **models,
        }

    async def read_quota(
        self,
        runner: Any,
        *,
        store: Any,
        db_call: Callable[..., Any],
        ttl_seconds: float,
        save_to_cache: bool = True,
    ) -> dict[str, Any] | None:
        """A guarded provider's free requests today, from its key (`GET <base>/key`): a reading with no window, whose
        `note` the quota view and the dashboard show. None for a provider with no read-out."""
        import asyncio

        _ = (store, db_call, ttl_seconds, save_to_cache)
        provider = getattr(runner, "provider", self.provider)
        if not provider.guarded:
            return None
        reading: dict[str, Any] = {"backend": provider.name, "pool": provider.name, "status": "unknown"}
        settings = getattr(runner, "_settings", None)
        key = lookup_key(provider, settings)
        if key is None:  # not set up, which is no failure to read
            return {**reading, "count_note": f"{provider.key_env} is not set: no {provider.label} job runs"}
        try:
            data = await asyncio.to_thread(read_key, provider.base_url_in(settings), key)
        except Exception as exc:  # noqa: BLE001 - said in the reading
            return {**reading, "error": f"the key check (GET /key) failed ({_failed(exc)})"}
        refused = key_refusal(provider, data)
        if refused:
            return {**reading, "error": refused}
        counts = free_requests(data)
        if counts is None:
            return {**reading, "error": "the key check gave no count of free requests"}
        reading["free_requests_today"] = counts
        reading["count_note"] = (f"free requests today: {counts.get('used', '?')} used, {counts.get('remaining', '?')} "
                                 f"left of {counts.get('limit', '?')} (the day starts at 00:00 UTC)")
        return reading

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
        label = self.provider.label
        combined = f"{error_text or ''}\n{stderr_text or ''}"
        local_state: ProviderState = "stopped" if process_stopped else "possibly_running"
        if any(p.search(combined) for p in _AUTH_PATTERNS):
            return ("failed", "auth_error", local_state, auth_guidance(self.provider,
                                                                       configured_key_env(self.provider)))
        if any(p.search(combined) for p in _QUOTA_PATTERNS) or RATE_LIMITED.search(combined):
            return (
                "failed",
                "quota_exceeded",
                local_state,
                f"{label}'s rate-limited free tier rejected the request (429 / rate limit). "
                "Wait briefly or delegate to another backend.",
            )
        refused = model_health.verdict(combined)
        if refused is not None:  # the runner names the model and those known to work (`KeyedRunner._learn`)
            return (
                "failed",
                "model_unavailable",
                local_state,
                f"The model {model_health.refused_words(self.name, refused[0])}. "
                f"Call backends(refresh_models=True) to see which {label} models work.",
            )
        return None

    def create_runner(self, settings: Settings) -> KeyedRunner:
        return KeyedRunner(settings, self.provider)

"""Which of a key-based provider's models answer, kept in `<state_dir>/chat/model_health.json`, and the one reader of
its model list.

A provider lists more models than it serves. NVIDIA lists some it has switched off (its 400 "DEGRADED function cannot
be invoked") and some it serves on the chat API only, which jobs cannot use (404 on `/responses`). Nothing in the code
says which: this record does, so there is no list of good models to go out of date. It is filled two ways:

- The check (`check`): one very small request to each listed chat model on `POST <base_url>/responses`, a few at a
  time (`CHECK_AT_ONCE`), each with a short limit (`CHECK_TIMEOUT`). Run on `backends(refresh_models=True)`, and when
  a job that named no model is refused its default and no working model is known. Never before each job.
- Learning (`note`): a job that completes marks its model as working; one refused as down or not on the API marks it so.

Each model is `works`, `down`, `not_on_api` or `unknown` (rate-limited, no answer, anything else: a 429 is never
`down`), with when that was set and a short reason. A `down` or `not_on_api` older than `DOUBT_AFTER` reads as
`unknown`, so the model is tried again.

The record, by provider: `{"nvidia": {"checked_at": <epoch seconds or absent>, "models": {"<id>": {"state": "works",
"at": <epoch seconds>, "why": "answered"}}}}`. Written whole, under the lock the chat's state files use, so two
processes' writes follow each other; a file that cannot be read is read as empty.

Every function takes the provider's name, and the check its base URL and key; the providers are those of
`keyed.PROVIDERS` (`PROVIDERS`, `LABELS`). The key goes only in the Authorization header to the address given, no
redirect is followed, every body read is bounded, and nothing raised or written holds the key. An address that counts
as paid (`paid.free_host`) is not checked, but for a guarded provider's own (OpenRouter's): there the check reads the
key first and asks nothing unless its credit limit is 0 (lock 2), and asks only the free models the price list says
cost nothing (lock 3, `keyed.model_refusal`). Its names find only free ids. Nothing here needs the chat extra."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_bridge import model_names, paid

WORKS, DOWN, NOT_ON_API, UNKNOWN = "works", "down", "not_on_api", "unknown"
DOUBT_AFTER = 6 * 3600.0  # seconds after which a `down` or `not_on_api` is tried again
CHECK_AT_ONCE = 4  # requests of one check at a time: the check shares the free tier's request limit with the jobs
CHECK_TIMEOUT = 25.0  # seconds for each model's answer
CHECK_PROMPT = "Say ok."
CHECK_TOKENS = 64  # enough for a model that thinks first to answer at all
ANSWER_MAX_BYTES = 256 * 1024
MODELS_TIMEOUT = 5.0  # seconds, for each step of the one `GET <base_url>/models`
MODELS_MAX_BYTES = 4 * 1024 * 1024
# A word of a model id that names a model that cannot chat: embedding, rerank, reward, guard and safety, speech,
# image and video ones. Matched at the start or end of each word of the id, so `nemoguard` and `embedqa` are caught.
NOT_CHAT = ("embed", "rerank", "retriever", "reward", "guard", "safety", "pii", "asr", "tts", "speech", "audio",
            "whisper", "parakeet", "canary", "fastpitch", "clip", "image", "video", "diffusion", "sdxl", "flux",
            "detector", "ocr")
CHAT_ENDPOINTS = ("chat", "responses")

# What a refused job's error says, as Codex reports the provider's answer.
_DOWN_TEXT = re.compile(r"DEGRADED function cannot be invoked", re.I)
_NOT_ON_API_TEXT = re.compile(r"\b404 Not Found\b[^\n]{0,200}/responses\b", re.I)
_SIZE = re.compile(r"\d+(?:\.\d+)?[bm]")  # "120b", "30b": a model's size, left out of its spoken name
_ACTIVE = re.compile(r"a\d+(?:\.\d+)?[bm]")  # "a12b": its active size


def __getattr__(name: str) -> Any:
    """`PROVIDERS`, the providers whose models are checked (a model of theirs runs only if the record allows), and
    `LABELS`, each as the lines name it: read from `keyed.PROVIDERS`, the one table of them, which imports this
    module."""
    if name in ("PROVIDERS", "LABELS"):
        from agent_bridge.backends.keyed import PROVIDERS

        return tuple(PROVIDERS) if name == "PROVIDERS" else {n: p.label for n, p in PROVIDERS.items()}
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _spec(provider: str) -> Any:
    from agent_bridge.backends.keyed import PROVIDERS

    return PROVIDERS.get(provider)


def _label(provider: str) -> str:
    spec = _spec(provider)
    return spec.label if spec is not None else provider


def eligible(provider: str, model: str) -> bool:
    """Whether the provider may run `model` at all (`keyed.eligible`): on a guarded one, free ids only."""
    from agent_bridge.backends.keyed import eligible

    return eligible(provider, model)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a failure: urllib would send the key on to wherever it points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def fetch_models(base_url: str, key: str, *, timeout: float = MODELS_TIMEOUT) -> list[dict[str, Any]]:
    """The entries of `GET <base_url>/models` (OpenAI's shape), asked with `key`. Raises on any failure; nothing it
    raises holds the key."""
    if not base_url.lower().startswith(("https://", "http://")):
        raise ValueError("the base URL is not http or https")
    request = urllib.request.Request(base_url.rstrip("/") + "/models",
                                     headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
        body = response.read(MODELS_MAX_BYTES + 1)
    if len(body) > MODELS_MAX_BYTES:
        raise ValueError("the model list is too large")
    data = json.loads(body).get("data")
    if not isinstance(data, list):
        raise ValueError("the model list has no data")
    return [entry for entry in data if isinstance(entry, dict)]


def chat_model_ids(entries: Sequence[dict[str, Any]]) -> list[str]:
    """The ids of the entries that may chat, in their order, each once: not one whose `supported_endpoints` names
    neither chat nor responses, nor one with a word of `NOT_CHAT` at the start or end of a word of its id."""
    ids: list[str] = []
    for entry in entries:
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id.strip() or model_id in ids:
            continue
        endpoints = entry.get("supported_endpoints")
        if isinstance(endpoints, list) and endpoints and not any(
                isinstance(e, str) and any(word in e.lower() for word in CHAT_ENDPOINTS) for e in endpoints):
            continue
        words = [w for w in re.split(r"[^a-z0-9]+", model_id.lower()) if w]
        if any(w.startswith(stem) or w.endswith(stem) for w in words for stem in NOT_CHAT):
            continue
        ids.append(model_id)
    return ids


def offered(provider: str, entries: Sequence[dict[str, Any]]) -> list[str]:
    """The ids of the entries that may chat (`chat_model_ids`); of a guarded provider only those lock 3 lets through
    (`keyed.model_refusal`): free ids the list itself prices at 0. What the check asks and abc's picker offers."""
    from agent_bridge.backends import keyed

    spec = keyed.PROVIDERS.get(provider)
    ids = chat_model_ids(entries)
    if spec is None or not spec.guarded:
        return ids
    listed = list(entries)
    return [m for m in ids if keyed.model_refusal(spec, m, listed) is None]


def record_path(state_dir: Path) -> Path:
    return Path(state_dir) / "chat" / "model_health.json"


def load(state_dir: Path) -> dict[str, Any]:
    """The whole record; empty when there is none or it cannot be read."""
    try:
        saved = json.loads(record_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _entry(saved: dict[str, Any], provider: str) -> dict[str, Any]:
    entry = saved.get(provider)
    return entry if isinstance(entry, dict) else {}


def _models(entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = entry.get("models")
    if not isinstance(raw, dict):
        return {}
    kinds = (WORKS, DOWN, NOT_ON_API, UNKNOWN)
    return {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("state") in kinds}


def states(state_dir: Path, provider: str, now: float | None = None) -> dict[str, dict[str, Any]]:
    """Each model the record holds: `{"state", "at", "why"}`, a `down` or `not_on_api` older than `DOUBT_AFTER` read
    as `unknown`."""
    now = time.time() if now is None else now
    out = {}
    for model, fact in _models(_entry(load(state_dir), provider)).items():
        at = fact.get("at") if isinstance(fact.get("at"), (int, float)) else 0.0
        state = fact["state"]
        if state in (DOWN, NOT_ON_API) and now - at > DOUBT_AFTER:
            state = UNKNOWN
        out[model] = {"state": state, "at": at, "why": str(fact.get("why") or "")}
    return out


def checked_at(state_dir: Path, provider: str) -> float | None:
    at = _entry(load(state_dir), provider).get("checked_at")
    return float(at) if isinstance(at, (int, float)) else None


def _write(state_dir: Path, provider: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """Puts `change(entry)` in place of the provider's entry, the file read again under the lock just before."""
    from agent_bridge.chat.models_seen import write_json
    from agent_bridge.chat.settings import locked

    path = record_path(state_dir)

    def merged() -> dict[str, Any]:
        saved = load(state_dir)
        return {**saved, provider: change(_entry(saved, provider))}

    with locked(path):
        write_json(path, merged)


def note(state_dir: Path, provider: str, model: str, state: str, why: str, now: float | None = None) -> None:
    """Keeps what a job learned of `model`. A model already kept as working is not written again: only a refusal's
    time matters, for `DOUBT_AFTER`."""
    now = time.time() if now is None else now
    held = _models(_entry(load(state_dir), provider)).get(model)
    if state == WORKS and held is not None and held.get("state") == WORKS:
        return

    def change(entry: dict[str, Any]) -> dict[str, Any]:
        return {**entry, "models": {**_models(entry), model: {"state": state, "at": now, "why": why}}}

    _write(state_dir, provider, change)


def verdict(text: str | None) -> tuple[str, str] | None:
    """`(state, why)` for a provider's refusal of a model, as a job's error gives it; None for any other failure."""
    if _DOWN_TEXT.search(text or ""):
        return DOWN, "refused as DEGRADED"
    if _NOT_ON_API_TEXT.search(text or ""):
        return NOT_ON_API, "404 on /responses"
    return None


def _words(text: str) -> list[str]:
    return [w.strip(".") for w in re.split(r"[^a-z0-9.]+", text.lower()) if w.strip(".")]


def _size(model: str) -> float:
    sizes = [float(w[:-1]) for w in _words(model.rsplit("/", 1)[-1]) if _SIZE.fullmatch(w) and w.endswith("b")]
    return max(sizes, default=0.0)


def _known(state_dir: Path, provider: str, also: Sequence[str] = ()) -> list[str]:
    """The ids the record, the kept model list (`model_names.load`) and `also` know, the list's order first; of a
    guarded provider, only free ones."""
    entry = model_names.load(state_dir).get(provider)
    raw = entry.get("models") if isinstance(entry, dict) else None
    listed = [m["id"] for m in raw or () if isinstance(m, dict) and isinstance(m.get("id"), str)]
    known = dict.fromkeys([*listed, *_models(_entry(load(state_dir), provider)), *also])
    return [m for m in known if eligible(provider, m)]


def _ranked(models: Sequence[str], facts: dict[str, dict[str, Any]]) -> list[str]:
    """Working first, then the not known, then those refused; the bigger and then the newer first within each."""
    rank = {WORKS: 0, UNKNOWN: 1, DOWN: 2, NOT_ON_API: 2}
    return sorted(models, key=lambda m: (rank.get((facts.get(m) or {}).get("state", UNKNOWN), 1), -_size(m),
                                         # the 1 ends a version, so 3.5 comes before 3
                                         (*(-v for v in model_names.family(m.rsplit("/", 1)[-1])[1]), 1)))


def working(state_dir: Path, provider: str, *, without: Collection[str] = ()) -> list[str]:
    """The models the record says work, the bigger and then the newer first."""
    facts = states(state_dir, provider)
    return _ranked([m for m, fact in facts.items() if fact["state"] == WORKS and m not in without], facts)


def match(state_dir: Path, provider: str, asked: str, *, also: Sequence[str] = ()) -> str:
    """The id a model asked for by name finds ("super", "qwen", "Nemotron 3.5 Super", "glm 5.3"): one each of whose
    words is a word of the id, or begins one ("qwen" finds `qwen4`); a working one first, then the bigger and newer.
    Among the ids the record and the kept list know, and `also`; of a guarded provider, free ids only. An id with a
    "/" is as asked, and so is a name that finds none (with no record and no list kept, every name)."""
    if "/" in asked:
        return asked
    want = _words(asked)
    known = _known(state_dir, provider, also)
    exact = [m for m in known if m.lower() == asked.strip().lower()]
    if exact or not want:
        return exact[0] if exact else asked

    def has(model: str) -> bool:
        words = _words(model)
        return all(w in words or (w.isalpha() and any(u.startswith(w) for u in words)) for w in want)

    hits = [m for m in known if has(m)]
    return _ranked(hits, states(state_dir, provider))[0] if hits else asked


def spoken(model: str) -> str:
    """A model's id in few words a person says and `match` finds: "nvidia/nemotron-3.5-super-vl-120b-a12b" is
    "Nemotron 3.5 Super VL", and "z-ai/glm-5.3:free" is "Glm 5.3"."""
    words = [w for w in re.split(r"[-_\s]+", model.rsplit("/", 1)[-1].split(":", 1)[0]) if w and not (
        _SIZE.fullmatch(w.lower()) or _ACTIVE.fullmatch(w.lower()))]
    return " ".join(w.upper() if w.isalpha() and len(w) <= 2 else w[:1].upper() + w[1:] for w in words) or model


def _when(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def refused_words(provider: str, state: str | None) -> str:
    """What follows a model's name to say why the provider refused it ("is down at NVIDIA (DEGRADED)")."""
    label = _label(provider)
    return {DOWN: f"is down at {label} (DEGRADED)",
            NOT_ON_API: f"is not on the API jobs use ({label} answered 404 on /responses)"}.get(
        state, f"was refused by {label}")


def unavailable(state_dir: Path, provider: str, model: str, state: str | None) -> str:
    """The line for a model the provider refused: why, as far as it is known, and the models known to work."""
    return _with_working(state_dir, provider, f"{model} {refused_words(provider, state)}.", without=(model,))


def unmatched(state_dir: Path, provider: str, asked: str) -> str:
    """The line for a name that finds none of the provider's models, and the models known to work."""
    return _with_working(state_dir, provider, f"No {_label(provider)} model matches {asked}.")


def _with_working(state_dir: Path, provider: str, why: str, *, without: Collection[str] = ()) -> str:
    others = working(state_dir, provider, without=without)
    if others:
        return f"{why} Models known to work: {', '.join(others)}."
    return (f"{why} No model is known to work yet: call backends(refresh_models=True) to check "
            f"{_label(provider)}'s models.")


def refusal(state_dir: Path, provider: str, model: str) -> str | None:
    """Why a job that names `model` is refused before it starts: the record says, and not long ago, that it is down
    or not on the API. None otherwise."""
    fact = states(state_dir, provider).get(model)
    if fact is None or fact["state"] not in (DOWN, NOT_ON_API):
        return None
    return f"{unavailable(state_dir, provider, model, fact['state'])} (Found {_when(fact['at'])}.)"


def facts(state_dir: Path, provider: str) -> dict[str, Any]:
    """What the `backends` tool says of the provider's models: those that work, those that do not and why, those not
    known, and when the check last ran. Empty when nothing is known."""
    found = states(state_dir, provider)
    at = checked_at(state_dir, provider)
    if not found and at is None:
        return {}
    failing = {m: f"{fact['why']}, {_when(fact['at'])}" for m, fact in found.items()
               if fact["state"] in (DOWN, NOT_ON_API)}
    return {
        "models_checked_at": _when(at) if at is not None else None,
        "models_work": working(state_dir, provider),
        "models_not_working": failing,
        "models_not_known": {m: fact["why"] for m, fact in found.items() if fact["state"] == UNKNOWN},
    }


def _ask(base_url: str, key: str, model: str, timeout: float) -> tuple[str, str]:
    """`(state, why)` of one model, from one very small request on `/responses`."""
    body = json.dumps({"model": model, "input": CHECK_PROMPT, "max_output_tokens": CHECK_TOKENS}).encode()
    request = urllib.request.Request(base_url.rstrip("/") + "/responses", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                              "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(ANSWER_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read(ANSWER_MAX_BYTES).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - no body: the status says enough
            text = ""
        finally:
            exc.close()
        if exc.code == 404:
            return NOT_ON_API, "404 on /responses"
        if exc.code == 400 and _DOWN_TEXT.search(text):
            return DOWN, "refused as DEGRADED"
        if exc.code == 429:
            return UNKNOWN, "rate-limited (429)"
        if 300 <= exc.code < 400:
            return UNKNOWN, f"redirected ({exc.code}), not followed"
        return UNKNOWN, f"HTTP {exc.code}"
    except TimeoutError:
        return UNKNOWN, f"no answer in {timeout:.0f} s"
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError):
            return UNKNOWN, f"no answer in {timeout:.0f} s"
        return UNKNOWN, "no connection"
    try:
        answer = json.loads(raw) if len(raw) <= ANSWER_MAX_BYTES else None
    except ValueError:
        answer = None
    if isinstance(answer, dict) and not answer.get("error") and (
            isinstance(answer.get("output"), list) or isinstance(answer.get("output_text"), str)):
        return WORKS, "answered"
    return UNKNOWN, "answered with no usable reply"


def check(provider: str, base_url: str, key: str, state_dir: Path, *, at_once: int | None = None,
          timeout: float = CHECK_TIMEOUT, until: float | None = None) -> dict[str, str]:
    """Asks each chat model the provider lists (`fetch_models`, `chat_model_ids`) for a very short answer, `at_once`
    (else the provider's own number) at a time, and keeps what each said in the record. `until` (a
    `time.monotonic()` time) leaves out the models not yet asked by then; what was known of them stays. Gives each
    model's state. Raises ValueError for an address that counts as paid, on a guarded provider's key that locks 2
    refuses, and on a list that cannot be read; nothing raised holds the key. Blocks: run it on a thread."""
    from agent_bridge.backends import keyed

    spec = keyed.PROVIDERS.get(provider)
    guarded = spec is not None and spec.guarded
    if not paid.free_host(base_url) and not (guarded and base_url == spec.base_url):
        raise ValueError(f"{urlsplit(base_url).hostname or base_url} counts as paid: its models are not checked.")
    if guarded:
        try:
            data = keyed.read_key(base_url, key)
        except Exception as exc:  # noqa: BLE001 - said in words of the check's own
            raise ValueError(f"the key check (GET /key) failed ({keyed._failed(exc)}): no model was asked") from None
        refused = keyed.key_refusal(spec, data)
        if refused:
            raise ValueError(f"{refused} No model was asked.")
    try:
        entries = fetch_models(base_url, key)
    except Exception as exc:  # noqa: BLE001 - said in words of the check's own
        raise ValueError(f"the model list could not be read ({type(exc).__name__})") from None
    listed = offered(provider, entries)
    if at_once is None:
        at_once = spec.check_at_once if spec is not None else CHECK_AT_ONCE

    def one(model: str) -> tuple[str, tuple[str, str] | None]:
        left = timeout if until is None else min(timeout, until - time.monotonic())
        return model, (_ask(base_url, key, model, left) if left > 1.0 else None)

    with ThreadPoolExecutor(max_workers=max(1, at_once)) as pool:
        found = {model: said for model, said in pool.map(one, listed) if said is not None}
    now = time.time()

    def change(entry: dict[str, Any]) -> dict[str, Any]:
        held = _models(entry)
        models = {m: {"state": found[m][0], "at": now, "why": found[m][1]} if m in found else held[m]
                  for m in listed if m in found or m in held}
        return {**entry, "checked_at": now, "models": models}

    _write(state_dir, provider, change)
    return {model: state for model, (state, _) in found.items()}

"""What each agent's plan lists, kept in `<state_dir>/chat/models.json`, and the newest of each family in few words.

The chat window fills the file (`chat/models_seen.py`, `chat/fresh.py`); the bridge's server reads it as it starts, to
tell the agent it serves which models there are to start jobs on (`names_line`), so no name is typed in here. Nothing
in this module needs the chat extra: the bridge runs without it."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

BACKENDS = {"agy": "neon", "codex": "codex", "nvidia": "nvidia", "openrouter": "openrouter"}  # Claude Code starts its
# own models itself
BRANDS = frozenset({"gpt", "gemini", "claude", "nvidia"})  # left out of a name: the backend says whose it is
LISTED_MOST = 6  # names of one agent; NVIDIA lists dozens, its configured model first
NAMES_MOST = 220  # characters of the whole list, whatever the agents list
# For an agent whose list abc has not seen yet: the families known when this was written. An agent not here (OpenRouter,
# whose free models come and go) is named only once its list is kept or its record knows models that work.
KNOWN = {"agy": ("Neon", "Hydrogen", "Carbon"), "codex": ("Astra", "Sol", "Luna"), "nvidia": ("Nemotron",)}

_VERSION = re.compile(r"\d+(?:\.\d+)*")


def _text(parts: Iterable[tuple[str, Iterable[str]]]) -> str:
    return "; ".join(f"`{backend}` {', '.join(short)}" for backend, short in parts)


FALLBACK = _text((BACKENDS[agent], short) for agent, short in KNOWN.items())


def models_path(state_dir: Path) -> Path:
    return Path(state_dir) / "chat" / "models.json"


def load(state_dir: Path) -> dict[str, Any]:
    try:
        saved = json.loads(models_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def family(label: str) -> tuple[str, tuple[int, ...]]:
    """A model's family and version from its label: "Gemini 4 Neon" is ("gemini neon", (4,))."""
    found = _VERSION.search(label)
    words = re.sub(r"[\W_]+", " ", _VERSION.sub(" ", label)).strip().lower()
    return words, tuple(int(part) for part in found[0].split(".")) if found else ()


def short_name(label: str) -> str:
    """"GPT-6.3-Astra" as "Astra 6.3", and "nvidia/nemotron-3-ultra-550b-a55b" as "Nemotron 3"."""
    if "/" in label:
        label = label.rsplit("/", 1)[1]
        found = _VERSION.search(label)
        words = [w for w in re.split(r"[\W_]+", label[:found.start()] if found else label) if w]
    else:
        found = _VERSION.search(label)
        words = [w for w in re.split(r"[\W_]+", _VERSION.sub(" ", label)) if w]
    kept = [w for w in words if w.lower() not in BRANDS] or words
    return " ".join([*(w[:1].upper() + w[1:] for w in kept), *([found[0]] if found else [])])


def current(labels: Iterable[str]) -> list[str]:
    """The labels that are the newest of their family, in their order; agy's Orchestrators (pairs of its other
    models) and another maker's model on agy left out."""
    labels = [label for label in labels if "orchestrator" not in label.lower()]
    newest: dict[str, tuple[int, ...]] = {}
    for label in labels:
        words, version = family(label)
        newest[words] = max(newest.get(words, ()), version)
    return [label for label in labels if family(label)[1] == newest[family(label)[0]]]


def listed_id(state_dir: Path, agent: str, asked: str) -> str:
    """The id an agent lists for a model asked for by the name it is told here ("Astra 6.3") or by its label; anything
    else as asked."""
    entry = load(state_dir).get(agent)
    raw = entry.get("models") if isinstance(entry, dict) else None
    want = asked.strip().lower()
    for m in raw or ():
        if isinstance(m, dict) and isinstance(m.get("id"), str) and isinstance(m.get("label"), str) and (
                want in (m["label"].lower(), short_name(m["label"]).lower())):
            return m["id"]
    return asked


def names(state_dir: Path, most: int = NAMES_MOST) -> str:
    """The models to start jobs on, by backend, cut at whole names to `most` characters; `KNOWN` for an
    agent with no list kept, and nothing for one not in `KNOWN`. Of a provider whose models are checked, those its
    record says work, when it says so."""
    from agent_bridge.backends import model_health

    saved, parts = load(state_dir), []
    for agent, backend in BACKENDS.items():
        works = model_health.working(state_dir, agent) if agent in model_health.PROVIDERS else []
        if works:
            parts.append((backend, list(dict.fromkeys(model_health.spoken(m) for m in works))[:LISTED_MOST]))
            continue
        entry = saved.get(agent)
        raw = entry.get("models") if isinstance(entry, dict) else None
        labels = [m["label"] for m in raw or () if isinstance(m, dict) and isinstance(m.get("label"), str)]
        if agent == "agy":  # its Claude models are the `agy-claude` and `agy-opus` backends
            labels = [label for label in labels if not label.lower().startswith("claude")]
        if agent in model_health.PROVIDERS:  # its configured model first, and of a guarded one a free one
            labels = [m["label"] for m in raw or () if isinstance(m, dict) and isinstance(m.get("label"), str)
                      and isinstance(m.get("id"), str) and model_health.eligible(agent, m["id"])][:1]
        short = list(dict.fromkeys(short_name(label) for label in current(labels)))[:LISTED_MOST]
        if short or agent in KNOWN:
            parts.append((backend, short or list(KNOWN[agent])))

    def text() -> str:
        return _text(parts)

    while len(text()) > most and any(len(short) > 1 for _, short in parts):
        max(parts, key=lambda part: len(part[1]))[1].pop()
    return text() if len(text()) <= most else FALLBACK

"""What each model is good for, weak at, and how much of it a plan includes: `model_notes.json`, a dated file with its
sources, read by `pick.py` (the share) and `abc agent models` (the words). A model is found by the words of its family,
whichever version a plan lists: the note says which version it was written of."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from agent_bridge import model_names


@dataclass(frozen=True)
class Note:
    words: frozenset[str]
    version: tuple[int, ...]
    good: str
    weak: str
    share: float = 1.0


def _words(label: str) -> tuple[frozenset[str], tuple[int, ...]]:
    words, version = model_names.family(label.rsplit("/", 1)[-1])
    return frozenset(words.split()) - model_names.BRANDS, version


@cache
def _file() -> tuple[str, dict[str, str], tuple[Note, ...]]:
    raw: dict[str, Any] = json.loads(Path(__file__).with_name("model_notes.json").read_text(encoding="utf-8"))
    return raw["checked"], raw["plans"], tuple(
        Note(*_words(one["model"]), one["good"], one["weak"], float(one.get("share", 1))) for one in raw["models"])


def checked() -> str:
    """The day the notes were last read against their sources."""
    return _file()[0]


def plan(pool: str) -> str | None:
    return _file()[1].get(pool)


def find(label: str) -> Note | None:
    """The note whose words are all in the model's name, the one with the most of them."""
    words, _ = _words(label)
    return max((note for note in _file()[2] if note.words <= words), key=lambda note: len(note.words), default=None)

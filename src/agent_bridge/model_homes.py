"""Which backend runs a family of models, for a job given to the wrong one.

A model is often asked for by its family's name alone ("Hydrogen"). Sent to a backend of another maker it fails only at
the provider, late and in words that do not help; here it is refused at once, with the backend that has it. A family
not listed is passed on as asked, so a new model needs no change here."""

from __future__ import annotations

import re

HOMES = {"neon": ("neon", "hydrogen", "carbon", "argon", "gemini"), "codex": ("astra", "sol", "luna", "terra"),
         "claude": ("opus", "sonnet", "haiku", "fable"), "nvidia": ("nemotron",)}
# Asked for as a model or an effort, each of these means: whatever is the default. Every backend and setting takes them all.
DEFAULT_WORDS = frozenset({"auto", "cli", "default", "inherit", "latest"})
# agy and openrouter run models of other makers too (OpenRouter serves Nemotron as well): they are never told no here
CHECKED = ("codex", "claude", "nvidia")


def misplaced(backend: str, model: str | None) -> str | None:
    """Why `model` is not `backend`'s, or None. An id with a "/" is a provider's own and is left alone."""
    if not model or "/" in model or backend not in CHECKED:
        return None
    words = set(re.split(r"[^a-z]+", model.lower()))
    if words & set(HOMES[backend]):
        return None
    for home, families in HOMES.items():
        if home != backend and words & set(families):
            return f"{model!r} is not a model of the {backend!r} backend: start it with backend={home!r}."
    return None

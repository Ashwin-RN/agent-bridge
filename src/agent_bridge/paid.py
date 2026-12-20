"""Nothing that bills by use runs unless the owner said so in abc's settings file.

abc runs the owner's subscriptions, NVIDIA's free endpoint and what runs on this PC. Where a backend is set up to bill
each call instead, its jobs are refused before anything starts. The owner allows one by naming it in
`<state dir>/chat/config.json`: `"paid": ["codex"]`. No tool argument does it, so an agent cannot allow it for itself.

Told from what is on this PC, and only when it says so: Codex signed in with an API key (`auth.json`) or
handed one from the environment, or the NVIDIA
backend pointed at another host. Claude Code jobs are already kept off API keys (`claude_auth`, "plan" unless the owner
set it).

OpenRouter's host bills by use, and is not free by itself (`free_host`). Its backend counts as not billed only because
it runs free models alone, behind locks that each stop a paid call (`backends/keyed.py`: the key's credit limit must
read 0, the model's prices must read 0). The paid route is not built: `"paid": ["openrouter"]` changes nothing."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

CODEX_KEYS = ("CODEX_API_KEY",)  # what `codex exec` takes over its sign-in
FREE_HOSTS = frozenset({"integrate.api.nvidia.com", "localhost"})
REFUSED = ("{what}, which bills by use. abc runs subscriptions, free and local models only, unless the owner allows it: "
           'add "paid": ["{backend}"] to {path}. Ask the owner; do not add it yourself.')


def _read(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def free_host(url: str) -> bool:
    """True for an address that does not bill by use: NVIDIA's free endpoint, this PC or a private network."""
    host = (urlsplit(url).hostname or "").lower()
    try:
        return host in FREE_HOSTS or ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def billed(backend: str, settings: Any) -> str | None:
    """What says `backend` bills by use, or None."""
    if backend == "codex":
        from agent_bridge.backends.codex import user_codex_home

        auth = _read(user_codex_home() / "auth.json")
        mode = auth.get("auth_mode")
        if mode == "apikey" or (mode is None and auth.get("OPENAI_API_KEY") and not auth.get("tokens")):
            return "Codex is signed in with an API key"
        for name in CODEX_KEYS:  # a job gets neither unless the owner's settings let it through
            if os.environ.get(name) and (settings.child_env == "inherit" or name in settings.child_env_keep):
                return f"Codex would be given {name}"
    from agent_bridge.backends.keyed import PROVIDERS

    provider = PROVIDERS.get(backend)
    if provider is not None and not provider.guarded and not free_host(base_url := provider.base_url_in(settings)):
        return f"The {backend} backend is set to {urlsplit(base_url).hostname}"
    return None


def refusal(backend: str, settings: Any) -> str | None:
    """Why a job on `backend` may not start, or None."""
    what = billed(backend, settings)
    if what is None:
        return None
    path = Path(settings.state_dir) / "chat" / "config.json"
    allowed = _read(path).get("paid")
    if isinstance(allowed, list) and backend in allowed:
        return None
    return REFUSED.format(what=what, backend=backend, path=path)

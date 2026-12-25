"""One request to a provider with its key. No redirect is followed.

A module of its own, imported by what is about to ask: `urllib.request` brings `http`, `email` and `ssl` with it, which
the status line, run every second or two, would load only because the config knows the providers."""

from __future__ import annotations

import json
import urllib.request
from typing import Any


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a failure: urllib would send the key on to wherever it points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def open_url(url: str, key: str, *, timeout: float, body: Any = None) -> Any:
    """The answer to `GET url`, or to a `POST` of `body` as JSON, to be read and closed by the caller. Raises as urllib
    does; nothing it raises holds the key."""
    sent = {} if body is None else {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key}", **sent, "Accept": "application/json"})
    return urllib.request.build_opener(NoRedirect).open(request, timeout=timeout)

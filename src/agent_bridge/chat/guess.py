"""abc's own guess of the owner's next message on Codex, agy, NVIDIA and OpenRouter: what Claude Code's
`--prompt-suggestions` is on Claude Code, made with one small call to a free model of NVIDIA's after each reply.

Off unless the `guess_nvidia` setting is `on` (`SessionOptions.guess_nvidia`), and never in print mode: what it sends
leaves the PC. What goes. After a turn that ended as it should (`completed`, and taken), only the owner's last message
(`MESSAGE_MOST`) and the end of the last reply (`REPLY_MOST`), both scrubbed as the work record scrubs them
(`record.scrub`). Nothing goes after a turn the work record would cut to the owner's message (a secrets file or a
connector, `record.SessionRecord`): the rule is the record's own, kept here on a record that writes nothing, so it holds
with the record off and on NVIDIA and OpenRouter, which the record does not keep. A sub-agent's work that taints the
turn later takes back a guess on its way or shown.

How. `POST <base URL>/chat/completions` on a thread of its own, as `fetch_models` asks for the model list: the
key read for the call as the bridge reads it (`lookup_nvidia_key`) and put only in the request, no redirect followed,
the answer bounded. Nothing is logged or stored, the key, the text or the guess. The answer comes back on the event
loop; it is dropped when it took longer than `WAIT_SECONDS`, when a turn has started or the owner has sent a message
since, and by the window when it is busy, something is queued or the prompt holds text. Every failure is silent; a rate
limit pauses the guess for `PAUSE_SECONDS`."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bridge.chat import record

ROUTES = frozenset({"codex", "agy", "nvidia", "openrouter"})  # Claude Code guesses with its own
# The model asked, and what goes with it: thinking off, else its answer is all thinking and no message. Measured on
# 2026-12-15: about half a second.
MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
MODEL_EXTRA: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": False}}
WAIT_SECONDS = 3.0
PAUSE_SECONDS = 300.0  # after a rate limit
MESSAGE_MOST = 600
REPLY_MOST = 1500
GUESS_MOST = 200
MAX_TOKENS = 48
ANSWER_MAX_BYTES = 64 * 1024
SYSTEM = ("You guess the next message a developer will type to their coding agent, from their last message and the end "
          "of the agent's reply. Answer with that message only: one short line in the developer's own voice, no quotes, "
          "no explanation. If there is no clear next step, answer with nothing.")


class RateLimited(Exception):
    pass


def one_line(text: Any) -> str:
    """A guess as it is shown: one line, no quotes around it, cut to `GUESS_MOST`; "" for none."""
    if not isinstance(text, str):
        return ""
    line = " ".join(text.split()).strip("\"'`")
    return line if len(line) <= GUESS_MOST else line[:GUESS_MOST].rstrip() + "…"


def ask(base_url: str, key: str, message: str, reply: str, *, timeout: float = WAIT_SECONDS) -> str:
    """The guess (`one_line`) from `MODEL`. Raises `RateLimited` on a 429 and anything else on any other failure;
    nothing it raises holds the key or the text."""
    from agent_bridge.backends.model_health import NoRedirect

    if not base_url.lower().startswith(("https://", "http://")):
        raise ValueError("the base URL is not http or https")
    body = {"model": MODEL, "max_tokens": MAX_TOKENS, "temperature": 0.2, "stream": False, **MODEL_EXTRA,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": f"The developer's last message:\n{message}\n\n"
                                                     f"The end of the agent's reply:\n{reply}"}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                     method="POST", headers={"Authorization": f"Bearer {key}",
                                                             "Content-Type": "application/json",
                                                             "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
            answer = response.read(ANSWER_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited from None
        raise ValueError(f"HTTP {exc.code}") from None
    if len(answer) > ANSWER_MAX_BYTES:
        raise ValueError("the answer is too large")
    return one_line(json.loads(answer)["choices"][0]["message"].get("content"))


def endpoint() -> tuple[str, str] | None:
    """NVIDIA's base URL and the key, read now as the bridge reads them; None when there is no key, or the
    host bills by use and the owner has not allowed it."""
    try:
        from agent_bridge import paid
        from agent_bridge.backends.nvidia import lookup_nvidia_key
        from agent_bridge.config import Settings

        settings = Settings.from_env()
        key = lookup_nvidia_key(settings) if paid.refusal("nvidia", settings) is None else None
    except Exception:  # noqa: BLE001
        return None
    return (settings.nvidia_base_url, key) if key else None


class _Unwritten:
    """The writer of the record kept for its rule only: every call does nothing."""

    def __getattr__(self, name: str) -> Callable[..., None]:
        return lambda *args, **kwargs: None


class _Rule(record.SessionRecord):
    """The work record's rule for a turn, with nothing written: the turn that ended (`ended`) and a count of what
    tainted a turn (`taints`), a sub-agent's later work included."""

    def __init__(self, route: str, options: Any, folder: Callable[[str], str | None] | None = None) -> None:
        super().__init__(Path(), route=route, options=options, writer=_Unwritten(),  # type: ignore[arg-type]
                         folder=folder)
        self.ended: Any = None
        self.taints = 0

    def _taint(self, turn: Any, task: str | None) -> None:
        super()._taint(turn, task)
        self.taints += 1

    def _end_turn(self) -> None:
        turn = self._turn
        super()._end_turn()
        self._held.clear()  # nothing is written, so nothing waits for a session id
        self.ended = turn  # its `tainted` decided by now


@dataclass(frozen=True)
class Asked:
    message: str
    reply: str
    generation: int


class Guesser:
    """One window's guess. Fed as the work record is (`owner`, `withdraw`, `steer`, `steer_dropped`, `event`);
    `event` gives what to ask after a turn that may be guessed after, and `start` asks it."""

    def __init__(self, route: str, options: Any, *, ask: Callable[..., str] = ask,
                 endpoint: Callable[[], tuple[str, str] | None] = endpoint,
                 clock: Callable[[], float] = time.monotonic, wait: float = WAIT_SECONDS,
                 pause: float = PAUSE_SECONDS, folder: Callable[[str], str | None] | None = None) -> None:
        # `folder`: agy's `known_folder`, as the work record is given it (`cli.session_record`): a reopened session's
        # commands are checked in its own folder, and nothing is asked while that is not known
        self.rule = _Rule(route, options, folder)
        self._ask, self._endpoint, self.clock, self.wait, self.pause = ask, endpoint, clock, wait, pause
        self.generation = 0  # one more for each turn started, message sent and taint: a guess asked before is stale
        self.paused_until = 0.0

    @classmethod
    def for_window(cls, orchestrator: Any, options: Any) -> Guesser | None:
        route = getattr(orchestrator, "name", "")
        if not getattr(options, "guess_nvidia", False) or route not in ROUTES:
            return None
        return cls(route, options, folder=getattr(orchestrator, "known_folder", None))

    def owner(self, text: str) -> Any:
        self.generation += 1
        return self.rule.owner(text)

    def withdraw(self, entry: Any) -> None:
        self.rule.withdraw(entry)

    def steer(self, message_id: str, text: str) -> None:
        self.rule.steer(message_id, text)

    def steer_dropped(self, message_id: str) -> None:
        self.rule.steer_dropped(message_id)

    def event(self, event: Any) -> Asked | None:
        taints, kind = self.rule.taints, type(event).__name__
        self.rule.ended = None
        self.rule.event(event)
        if kind == "TurnStarted" or self.rule.taints != taints:
            self.generation += 1
        turn = self.rule.ended
        if (kind != "TurnEnded" or turn is None or turn.tainted or not turn.owners or not turn.reply
                or self.rule._unfiled is not None
                or getattr(event, "status", None) != "completed" or not getattr(event, "taken", True)):
            return None
        reply = record.scrub(turn.reply[-(REPLY_MOST + record.SCRUB_WINDOW):])[-REPLY_MOST:]
        return Asked(record.kept_text(turn.owners[-1].text, MESSAGE_MOST), reply, self.generation)

    def start(self, asked: Asked, deliver: Callable[[str], None]) -> bool:
        """Asks on a thread of its own, which reads the key too; `deliver` is called on the event loop with a guess
        still of use. False when nothing was asked: paused after a rate limit."""
        if self.clock() < self.paused_until:
            return False
        loop, began = asyncio.get_running_loop(), self.clock()

        def done(text: str) -> None:
            if text and self.generation == asked.generation and self.clock() - began <= self.wait:
                deliver(text)

        def run() -> None:
            try:
                found = self._endpoint()
                if found is None:  # no key: nothing asked, nothing said
                    return
                text = self._ask(found[0], found[1], asked.message, asked.reply, timeout=self.wait)
            except RateLimited:
                self.paused_until = self.clock() + self.pause
                return
            except Exception:  # noqa: BLE001 - any failure is no guess, said nowhere
                return
            try:
                loop.call_soon_threadsafe(done, text)
            except RuntimeError:
                pass  # the loop is closed: the window is gone

        threading.Thread(target=run, name="abc-guess", daemon=True).start()
        return True

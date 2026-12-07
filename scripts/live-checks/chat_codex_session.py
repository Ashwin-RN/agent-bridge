"""Drive one real Codex session through the chat adapter and print every event.

Run from the checkout:  uv run python scripts/live-checks/chat_codex_session.py [--model M] [--effort low]
                        [--cwd <empty folder>] [--mode workspace|ask|full-access] [--no-isolate-bridge]

Not part of the test suite. It starts the real `codex app-server --stdio` once, in a throwaway working
folder, with `AGENT_BRIDGE_STATE_DIR` set to a temp folder, and does in order:

1. start-up: `SessionReady` with the models, the session id, the version and the mode asked for
   (`--mode`, the adapter's default when not given; `--mode full-access` starts the session with
   `skip_permissions`, as `abc --dangerously-skip-permissions` does, so Codex runs with no sandbox);
2. one short turn at the effort given (low by default): a one-word reply. In a mode that never asks, no
   `ApprovalRequested` may arrive; in `ask` mode one that does is answered No;
3. a usage refresh after the turn (the context meter and the plan's limits).

`--isolate-bridge` (on by default) gives the bridge server that Codex starts a temp state folder, through the
adapter's `bridge_env`, so it never opens the real one. When the session lists an `agent-bridge` server, the
check "the bridge opened the temp state folder" proves it: the server makes its database there. With
`--no-isolate-bridge` the bridge server uses the real state folder, as it does in everyday use.

It prints the adapter's events only. It never prints the wire, the `account/read` reply (it holds the
account's email) or any environment variable. Prints PASS or FAIL for each check and exits 1 on a
failure. Spends a little of the Codex plan.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from agent_bridge.chat.codex import DEFAULT_MODE, MODES, CodexOrchestrator  # noqa: E402
from agent_bridge.chat.contract import (  # noqa: E402
    Activity,
    ApprovalRequested,
    SessionEnded,
    SessionOptions,
    SessionReady,
    TurnEnded,
    UsageUpdated,
)

T0 = time.monotonic()


def show(event: Any) -> None:
    stamp = f"[{time.monotonic() - T0:6.1f}]"
    if isinstance(event, Activity):
        e = event.event
        if e.kind in {"message_delta", "thinking_delta"}:
            return
        text = e.text or e.output or ""
        print(f"{stamp} activity {e.kind} {e.tool or ''} {str(text)[:160]!r}")
    elif isinstance(event, SessionReady):
        caps = event.capabilities
        print(f"{stamp} SessionReady session={event.session_id} model={event.model} effort={event.effort} "
              f"version={event.version} mcp={[(m.name, m.status) for m in event.mcp_servers]} "
              f"models={[m.id for m in caps.models]}")
    else:
        print(f"{stamp} {str(event)[:400]}")


class Run:
    def __init__(self, orch: CodexOrchestrator) -> None:
        self.orch = orch
        self.events: list[Any] = []
        self.deltas = 0
        # Events are pumped into a queue: cancelling a wait on the generator itself would end it.
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.pump = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        async for event in self.orch.events():
            await self.queue.put(event)
        await self.queue.put(None)

    async def until(self, pred, timeout: float = 120) -> Any:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                event = await asyncio.wait_for(self.queue.get(), max(0.1, end - time.monotonic()))
            except (TimeoutError, asyncio.TimeoutError):
                break
            if event is None:
                return None
            self.events.append(event)
            show(event)
            if isinstance(event, Activity) and event.event.kind == "message_delta":
                self.deltas += 1
            if pred(event):
                return event
        print(f"   (gave up waiting after {timeout:.0f}s)")
        return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--cwd")
    ap.add_argument("--mode", default=DEFAULT_MODE, choices=sorted(MODES))
    ap.add_argument("--isolate-bridge", action=argparse.BooleanOptionalAction, default=True,
                    help="give the bridge server Codex starts a temp state folder (default on)")
    args = ap.parse_args()
    cwd = Path(args.cwd) if args.cwd else Path(tempfile.mkdtemp(prefix="chat-codex-live-"))
    cwd.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="chat-codex-live-state-"))
    bridge_state: Path | None = None
    if args.isolate_bridge:
        bridge_state = Path(tempfile.mkdtemp(prefix="chat-codex-live-bridge-"))
    orch = CodexOrchestrator(bridge_env={"AGENT_BRIDGE_STATE_DIR": str(bridge_state)} if bridge_state else None)
    full = args.mode == "full-access"  # abc starts it only with --dangerously-skip-permissions
    options = SessionOptions(cwd=str(cwd), model=args.model, effort=args.effort, mode=None if full else args.mode,
                             skip_permissions=full, env={"AGENT_BRIDGE_STATE_DIR": str(state)})
    never_asks = MODES[args.mode].approval_policy == "never"
    print(f"cwd {cwd}  mode {args.mode}  isolated bridge {args.isolate_bridge}")
    checks: list[tuple[str, bool]] = []
    run = Run(orch)
    pid = None
    try:
        await orch.start(options)
        pid = orch._peer.pid if orch._peer else None
        ready = await run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
        checks.append(("SessionReady after the handshake", isinstance(ready, SessionReady)))
        if not isinstance(ready, SessionReady):
            return 1
        checks.append(("models listed", bool(ready.capabilities.models)))
        checks.append(("a session id and a version", bool(ready.session_id and ready.version)))
        checks.append((f"the session is in mode {args.mode}", ready.mode == args.mode))

        await orch.send("Reply with the single word: ok. Use no tools.")
        while True:
            end = await run.until(lambda e: isinstance(e, (TurnEnded, ApprovalRequested)), 150)
            if not isinstance(end, ApprovalRequested):
                break
            await orch.answer(end.request_id, "deny")  # a turn that asks is never left waiting
        asked = [e for e in run.events if isinstance(e, ApprovalRequested)]
        if never_asks:
            checks.append(("no approval asked in a mode that never asks", not asked))
        replies = [e.event.text for e in run.events if isinstance(e, Activity) and e.event.kind == "message"]
        checks.append(("the turn completed", bool(end and end.status == "completed")))
        checks.append(("the reply streamed as message_delta", run.deltas > 0))
        checks.append(("the reply says ok", bool(replies and "ok" in replies[-1].lower())))
        checks.append(("the turn carries token counts", bool(end and end.usage)))

        await orch.refresh_usage()
        usage = await run.until(lambda e: isinstance(e, UsageUpdated) and e.context_size is not None, 30)
        checks.append(("context meter after the refresh", bool(usage and usage.context_used)))
    finally:
        await orch.close()
        tail = await run.until(lambda e: isinstance(e, SessionEnded), 15)
        checks.append(("SessionEnded after close", isinstance(tail, SessionEnded)))
        if pid:
            from agent_bridge.process_control import is_pid_alive

            checks.append(("no process left behind", not is_pid_alive(pid)))
        servers = {server.name for e in run.events if isinstance(e, SessionReady) for server in e.mcp_servers}
        if bridge_state is not None and "agent-bridge" in servers:
            checks.append(("the bridge opened the temp state folder", (bridge_state / "bridge.db").exists()))
    failed = 0
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
        failed += not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

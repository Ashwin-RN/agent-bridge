"""Drive one real Claude Code session through the chat adapter and print every event.

Run from the checkout:  uv run python scripts/live-checks/chat_claude_session.py [--model haiku] [--effort low]
                        [--cwd <empty folder>] [--wire <file>]

Not part of the test suite. It starts the real `claude` once, with `--strict-mcp-config` so no MCP server
(and so no bridge) is loaded, in a throwaway working folder, and does in order:

1. turn 1: Claude is asked to write a file and run a command. The file write is allowed ("allow always"
   when offered, which switches the session to accept edits), the command is denied with a message;
2. the mode goes back to default, the model is switched to sonnet and back, the effort to medium and back;
3. a usage refresh (the context meter);
4. turn 2: a command started in the background; once its task is seen it is stopped with stop_task;
5. turn 3: a long command; the turn is interrupted while its approval is still open;
6. turn 4: a one-word reply, to show the session still works after the interrupt.

Prints PASS or FAIL for each check and exits 1 on a failure. Spends a little of the Claude plan.
"""

from __future__ import annotations

import argparse
import asyncio
import json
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

from agent_bridge.chat.claude import ClaudeOrchestrator  # noqa: E402
from agent_bridge.chat.contract import (  # noqa: E402
    Activity,
    ApprovalClosed,
    ApprovalRequested,
    SessionEnded,
    SessionOptions,
    SessionReady,
    StateChanged,
    TaskUpdated,
    TurnEnded,
    UsageUpdated,
)

T0 = time.monotonic()


def show(event: Any) -> None:
    if isinstance(event, Activity):
        e = event.event
        if e.kind in {"message_delta", "thinking_delta"}:
            return
        text = e.text or e.output or (json.dumps(e.input)[:120] if e.input else "")
        print(f"[{time.monotonic() - T0:6.1f}] activity {e.kind} {e.tool or ''} {str(text)[:160]!r}")
    elif isinstance(event, SessionReady):
        caps = event.capabilities
        print(f"[{time.monotonic() - T0:6.1f}] SessionReady session={event.session_id} model={event.model} "
              f"effort={event.effort} mode={event.mode} version={event.version} tools={len(event.tools)} "
              f"mcp={[m.name for m in event.mcp_servers]} models={[m.id for m in caps.models]} "
              f"modes={[m.id for m in caps.modes]} commands={len(event.slash_commands)}")
    else:
        print(f"[{time.monotonic() - T0:6.1f}] {str(event)[:400]}")


class Run:
    def __init__(self, orch: ClaudeOrchestrator) -> None:
        self.orch = orch
        self.events: list[Any] = []
        # Events are pumped into a queue: cancelling a wait on the generator itself would end it.
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.pump = asyncio.create_task(self._pump())
        self.policy: dict[str, str] = {}  # approval kind -> "always", "allow", "deny" or "hold"
        self.held: list[ApprovalRequested] = []
        self.deltas = 0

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
            if isinstance(event, Activity) and event.event.kind in {"message_delta", "thinking_delta"}:
                self.deltas += 1
            if isinstance(event, ApprovalRequested):
                await self.decide(event)
            if pred(event):
                return event
        print(f"   (gave up waiting after {timeout:.0f}s)")
        return None

    async def idle(self, timeout: float = 90) -> None:
        """Wait out a turn Claude Code started by itself, so the next send() is not refused as busy."""
        if self.orch._turn_id is not None:
            await self.until(lambda e: isinstance(e, TurnEnded), timeout)

    async def decide(self, event: ApprovalRequested) -> None:
        rule = self.policy.get(event.kind, "allow")
        kinds = {o.kind: o.id for o in event.options}
        print(f"   approval {event.kind} {event.tool}: options {[o.id for o in event.options]} -> {rule}")
        if rule == "hold":
            self.held.append(event)
        elif rule == "deny":
            await self.orch.answer(event.request_id, kinds["deny"], message="Not now, thanks.")
        elif rule == "always" and "allow_always" in kinds:
            await self.orch.answer(event.request_id, kinds["allow_always"])
        else:
            await self.orch.answer(event.request_id, kinds["allow_once"])


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--cwd")
    ap.add_argument("--wire", help="write every JSON line on the wire to this file")
    args = ap.parse_args()
    cwd = Path(args.cwd) if args.cwd else Path(tempfile.mkdtemp(prefix="chat-claude-live-"))
    cwd.mkdir(parents=True, exist_ok=True)
    wire = open(args.wire, "w", encoding="utf-8") if args.wire else None

    def wire_log(direction: str, obj: Any) -> None:
        if wire:
            wire.write(json.dumps({"t": round(time.monotonic() - T0, 2), "dir": direction, "msg": obj}) + "\n")
            wire.flush()

    state = Path(tempfile.mkdtemp(prefix="chat-claude-live-state-"))
    orch = ClaudeOrchestrator(wire_log=wire_log)
    options = SessionOptions(
        cwd=str(cwd), model=args.model, effort=args.effort, mode="default",
        extra_args=("--strict-mcp-config",), env={"AGENT_BRIDGE_STATE_DIR": str(state)},
    )
    print(f"cwd {cwd}")
    checks: list[tuple[str, bool]] = []
    run = Run(orch)
    pid = None
    try:
        await orch.start(options)
        pid = orch._proc.pid if orch._proc else None
        ready = await run.until(lambda e: isinstance(e, (SessionReady, SessionEnded)), 60)
        checks.append(("SessionReady from the initialize reply", isinstance(ready, SessionReady)))
        if not isinstance(ready, SessionReady):
            return 1
        asked_id = ready.session_id

        # Turn 1: one approval allowed (always, if offered), one denied.
        run.policy = {"edit": "always", "command": "deny"}
        await orch.send('Create a file named a.txt containing the word ok. Then run this exact command: '
                        'python -c "print(1)". Then say in one line what happened.')
        ready2 = await run.until(lambda e: isinstance(e, SessionReady), 60)
        checks.append(("second SessionReady keeps the --session-id", bool(ready2 and ready2.session_id == asked_id)))
        checks.append(("tools known after the first init", bool(ready2 and ready2.tools)))
        end1 = await run.until(lambda e: isinstance(e, TurnEnded), 150)
        checks.append(("turn 1 completed", bool(end1 and end1.status == "completed")))
        checks.append(("text streamed as message_delta", run.deltas > 0))
        approvals = [e for e in run.events if isinstance(e, ApprovalRequested)]
        checks.append(("an edit approval and a command approval", {a.kind for a in approvals} >= {"edit", "command"}))
        checks.append(("a.txt written", (cwd / "a.txt").exists()))
        checks.append(("allow always switched the mode to acceptEdits",
                       any(isinstance(e, StateChanged) and e.mode == "acceptEdits" for e in run.events)))

        # Mode, model and effort.
        await orch.set_mode("default")
        await run.until(lambda e: isinstance(e, StateChanged) and e.mode == "default", 20)
        await orch.set_model("sonnet")
        s1 = await run.until(lambda e: isinstance(e, StateChanged) and e.model, 20)
        await orch.set_model(args.model)
        s2 = await run.until(lambda e: isinstance(e, StateChanged) and e.model, 20)
        checks.append(("model switched away and back", bool(s1 and s2 and s1.model == "sonnet" and s2.model == args.model)))
        await orch.set_effort("medium")
        e1 = await run.until(lambda e: isinstance(e, StateChanged) and e.effort, 20)
        await orch._control({"subtype": "get_settings"})  # read back what Claude Code now holds (wire log)
        await asyncio.sleep(2)
        await orch.set_effort(args.effort if args.effort in ("low", "medium", "high", "xhigh") else "low")
        await run.until(lambda e: isinstance(e, StateChanged) and e.effort, 20)
        checks.append(("effort change acknowledged", bool(e1 and e1.effort == "medium")))

        # Usage.
        await orch.refresh_usage()
        u = await run.until(lambda e: isinstance(e, UsageUpdated) and e.context_used is not None, 30)
        checks.append(("context meter", bool(u and u.context_size)))

        # Turn 2: a background command, then stop_task.
        run.policy = {"command": "allow"}
        await run.idle()
        await orch.send('Start this command as a background task (run_in_background true), do not wait for it, '
                        'and reply with one line: python -c "import time; time.sleep(120)"')
        started = await run.until(lambda e: isinstance(e, TaskUpdated) and e.state == "started", 120)
        await run.until(lambda e: isinstance(e, TurnEnded), 120)
        if started:
            await orch.stop_task(started.task_id)
            stopped = await run.until(lambda e: isinstance(e, TaskUpdated) and e.task_id == started.task_id
                                      and e.state in {"stopped", "failed", "finished"}, 40)
            checks.append(("stop_task stopped the background task", bool(stopped and stopped.state == "stopped")))
            # A stopped task may make Claude start a turn of its own; let it finish.
            await run.until(lambda e: isinstance(e, TurnEnded), 30)
        else:
            checks.append(("a background task was reported", False))

        # Turn 3: interrupt while an approval is open.
        run.policy = {"command": "hold"}
        await run.idle()
        await orch.send('Run this exact command and wait for it: python -c "import time; time.sleep(90)". '
                        'Then say it finished.')
        await run.until(lambda e: isinstance(e, ApprovalRequested), 90)
        await asyncio.sleep(1)
        await orch.interrupt()
        end3 = await run.until(lambda e: isinstance(e, TurnEnded), 60)
        held = {a.request_id for a in run.held}
        closed = [e for e in run.events if isinstance(e, ApprovalClosed) and e.request_id in held]
        checks.append(("interrupt ended the turn as interrupted", bool(end3 and end3.status == "interrupted")))
        checks.append(("the open approval was closed as cancelled", bool(closed and closed[0].reason == "cancelled")))

        # Turn 4: still alive.
        await run.idle()
        await orch.send("Reply with the single word: alive")
        end4 = await run.until(lambda e: isinstance(e, TurnEnded), 90)
        replies = [e.event.text for e in run.events if isinstance(e, Activity) and e.event.kind == "message"]
        checks.append(("the session works after the interrupt", bool(end4 and end4.status == "completed"
                                                                       and replies and "alive" in replies[-1].lower())))
    finally:
        await orch.close()
        tail = await run.until(lambda e: isinstance(e, SessionEnded), 15)
        checks.append(("SessionEnded after close", isinstance(tail, SessionEnded)))
        if pid:
            from agent_bridge.process_control import is_pid_alive

            checks.append(("no process left behind", not is_pid_alive(pid)))
        if wire:
            wire.close()
    failed = 0
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
        failed += not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

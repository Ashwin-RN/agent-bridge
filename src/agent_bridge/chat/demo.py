"""`abc --demo`: the screen on a scripted session that shows every feature and spends no quota."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from agent_bridge.chat.contract import (
    Activity,
    ApprovalOption,
    ApprovalRequested,
    Capabilities,
    Choice,
    ModelChoice,
    RateLimit,
    SessionReady,
    SlashCommand,
    TaskUpdated,
    TurnEnded,
    TurnStarted,
    UsageUpdated,
)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent

CAPABILITIES = Capabilities(
    models=(
        ModelChoice("large", "Large", "Most capable", efforts=("low", "medium", "high"), default_effort="high"),
        ModelChoice("medium", "Medium", "Balanced", efforts=("low", "medium", "high"), default_effort="medium"),
        ModelChoice("small", "Small", "Fastest"),
    ),
    efforts=("low", "medium", "high"),
    modes=(
        Choice("default", "Default", "Ask before edits and commands"),
        Choice("accept_edits", "Accept edits", "Edit files without asking"),
        Choice("plan", "Plan", "Read and plan, change nothing"),
        Choice("bypass", "Bypass permissions", "Never ask"),
    ),
    plan_mode_id="plan",
    switch_model=True,
    switch_effort=True,
    switch_mode=True,
    context_meter=True,
    slash_passthrough=True,
    background_tasks=True,
    stop_task=True,
    unattended_modes=("bypass",),
    mcp_edit=True,
    mcp_scopes=(Choice("user", "User", "Every project"), Choice("project", "Project", "This folder only")),
)

# What the demo says for `/mcp add` and `/mcp remove` (contract rule 16): it writes nothing.
MCP_LINES = ("The demo would run the agent's own command to add or remove the server.",
             "Nothing is written: this is the demo.")
MCP_DONE = ("Nothing was written: this is the demo.",)

COMMANDS = (
    SlashCommand("compact", "Summarise the conversation to free context", source="builtin"),
    SlashCommand("review", "Review the current change", source="skill"),
    SlashCommand("status", "Show the session's setup", source="builtin"),
)

REPLY = (
    "I'll look at how the history file is written, then fix the off-by-one.\n\n"
    "## What I found\n\n"
    "- `load()` keeps **one entry too few** when the file is full.\n"
    "- The write path is fine.\n\n"
    "```python\nentries = entries[-KEEP:]\n```\n"
)

DIFF = (
    "--- a/history.py\n+++ b/history.py\n@@ -38,5 +38,5 @@\n"
    "             entries.append(record[\"text\"])\n"
    "-        return entries[-KEEP + 1:]\n"
    "+        return entries[-KEEP:]\n"
    " \n"
    "     def add(self, text: str) -> None:\n"
)

PLAN = (
    "# Plan: faster history search\n\n"
    "1. Keep an index of entries by first word.\n"
    "2. Search the index before the full list.\n"
    "3. Add a test with 10,000 entries.\n"
)


def _chunks(text: str, size: int = 9) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _a(kind: str, **fields: object) -> Activity:
    return Activity(StreamEvent(kind, **fields))  # type: ignore[arg-type]


def demo_turns() -> list[list[object]]:
    first: list[object] = [TurnStarted("t1")]
    first.append(_a("thinking", text="The user wants the history bug fixed. Read the file first.", item_id="th1"))
    first += [_a("message_delta", text=piece, item_id="m1") for piece in _chunks(REPLY)]
    first.append(_a("message", text=REPLY, item_id="m1"))
    first.append(_a("tool_call", tool="Read", input={"file_path": "src/history.py"}, item_id="c1"))
    first.append(_a("tool_result", tool="Read", output="\n".join(f"line {n}" for n in range(1, 61)), item_id="c1", status="ok"))
    first.append(_a("tool_call", tool="Grep", input={"pattern": "KEEP"}, item_id="c2"))
    first.append(_a("tool_result", tool="Grep", output="src/history.py:9:KEEP = 1000\nsrc/history.py:40:entries[-KEEP + 1:]", item_id="c2", status="ok"))
    first.append(_a("tool_call", tool="Task", input={"description": "Check other readers of the file"}, item_id="c3"))
    first.append(_a("tool_call", tool="Glob", input={"pattern": "**/*.py"}, item_id="c4", parent_id="c3"))
    first.append(_a("tool_result", tool="Glob", output="src/a.py\nsrc/b.py\nsrc/history.py", item_id="c4", parent_id="c3", status="ok"))
    first.append(_a("tool_result", tool="Task", output="No other reader trims the list.", item_id="c3", status="ok"))
    first.append(_a("tool_call", tool="Edit", input={"file_path": "src/history.py"}, item_id="c5"))
    first.append(_a("file_edit", tool="Edit", path="src/history.py", text=DIFF, item_id="c5", status="ok"))
    first.append(
        ApprovalRequested(
            "r1",
            "command",
            "Bash command",
            (
                ApprovalOption("yes", "Yes", "allow_once"),
                ApprovalOption("always", "Yes, and don't ask again for this command", "allow_always"),
                ApprovalOption("no", "No, and tell the agent what to do differently", "deny"),
            ),
            tool="Bash",
            input={"command": "uv run pytest tests/test_history.py -q"},
            detail="uv run pytest tests/test_history.py -q\nRun the history tests",
            can_edit_input=True,
            can_add_message=True,
            item_id="c6",
        )
    )
    first.append(_a("command", tool="Bash", text="uv run pytest tests/test_history.py -q", item_id="c6"))
    first += [_a("command_output", text=piece, item_id="c6") for piece in (".", ".", ".", ".", "\n4 passed in 0.31s\n")]
    first.append(_a("command_result", tool="Bash", output="....\n4 passed in 0.31s", item_id="c6", status="ok", exit_code=0))
    first += [_a("message_delta", text=piece, item_id="m2") for piece in _chunks("Fixed: the history keeps its last 1,000 entries again, and the tests pass.")]
    first.append(UsageUpdated(context_used=46_000, context_size=200_000))
    first.append(TurnEnded("t1"))

    second: list[object] = [TurnStarted("t2")]
    second.append(_a("message", text="Here is the plan.", item_id="m3"))
    second.append(
        ApprovalRequested(
            "r2",
            "plan",
            "Ready to code?",
            (
                ApprovalOption("auto", "Yes, and accept edits", "allow_always"),
                ApprovalOption("ask", "Yes, and ask before each edit", "allow_once"),
                ApprovalOption("keep", "No, keep planning", "deny"),
            ),
            input={"plan": PLAN},
            detail=PLAN,
            can_edit_input=True,
            can_add_message=True,
        )
    )
    second.append(_a("message", text="Starting on step 1.", item_id="m4"))
    second.append(TurnEnded("t2"))

    long_turn: list[object] = [TurnStarted("t3")]
    long_turn.append(_a("tool_call", tool="Bash", input={"command": "uv run pytest -q"}, item_id="c7"))
    long_turn += [_a("notice", text=f"still running ({n}0s)") for n in range(1, 30)]
    long_turn.append(_a("tool_result", tool="Bash", output="550 passed", item_id="c7", status="ok"))
    long_turn.append(TurnEnded("t3"))

    follow = [[TurnStarted(f"t{n}"), _a("message", text="Done.", item_id=f"m{n}"), TurnEnded(f"t{n}")] for n in range(4, 30)]
    return [first, second, long_turn, *follow]


def demo_tasks() -> list[TaskUpdated]:
    return [
        TaskUpdated("j1", "progress", kind="bridge", label="Review the diff", backend="codex", detail="reading src/history.py"),
        TaskUpdated("j2", "progress", kind="agent", label="Search for other readers", backend="neon", detail="grep KEEP"),
        TaskUpdated("j3", "finished", kind="shell", label="Lint", backend="shell", detail="0 problems"),
    ]


def demo_limits(now: datetime | None = None) -> UsageUpdated:
    """The answer `/usage` gets in the demo: two made-up windows, resetting a while from now."""
    now = now or datetime.now(timezone.utc)

    def at(delta: timedelta) -> str:
        return (now + delta).astimezone(timezone.utc).isoformat(timespec="seconds")

    return UsageUpdated(limits=(
        RateLimit("five_hour", 23.0, at(timedelta(hours=2, minutes=14)), label="5-hour window"),
        RateLimit("weekly", 61.5, at(timedelta(days=3, hours=4)), status="warning", label="Week"),
    ), answers="read_limits")


def demo_orchestrator(cwd: str, *, delay: float = 0.05) -> ScriptedOrchestrator:
    ready = SessionReady(
        session_id="demo",
        model="large",
        effort="high",
        mode="default",
        cwd=cwd,
        capabilities=CAPABILITIES,
        slash_commands=COMMANDS,
        orchestrator="demo",
        version=None,
    )
    orchestrator = ScriptedOrchestrator(ready, demo_turns(), delay=delay,
                                        usage=UsageUpdated(context_used=30_000, context_size=200_000),
                                        limits=[demo_limits()],
                                        mcp_lines=MCP_LINES, mcp_done=MCP_DONE)
    orchestrator.push(UsageUpdated(context_used=30_000, context_size=200_000), *demo_tasks())
    return orchestrator

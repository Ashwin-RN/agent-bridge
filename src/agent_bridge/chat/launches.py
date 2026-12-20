"""A sub-agent started through the bridge, in the words used for the agent's own: what it was given to do and who does
it. The step in the conversation, the permission question and the task's row all take them from here."""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any

from agent_bridge.chat.contract import ApprovalRequested
from agent_bridge.model_homes import HOMES

RUN = re.compile(r"(?:mcp__agent-bridge__|agent-bridge\.)run")
COMPANIES = {"codex": "Codex", "claude": "Claude", "nvidia": "NVIDIA", "nemotron": "NVIDIA", "nim": "NVIDIA",
             "openrouter": "OpenRouter",
             "neon": "Antigravity", "agy": "Antigravity", "antigravity": "Antigravity"}
_NOT_A_NAME = {"gpt", "gemini", "claude", "nvidia", "minimal", "low", "medium", "high", "xhigh", "max", "default", "auto",
               "latest", "agy"}
TASK_CHARS = 60


def is_launch(tool: str | None) -> bool:
    return bool(tool) and RUN.fullmatch(tool or "") is not None


def model_words(model: str | None) -> str:
    """A model's family as it is spoken of: `gpt-6.3-astra` is "Astra", `gemini-4-hydrogen-medium` "Hydrogen"."""
    words = re.split(r"[-_\s]+", (model or "").rsplit("/", 1)[-1])
    return " ".join(w.capitalize() for w in words if w.isalpha() and w.lower() not in _NOT_A_NAME)


def company(backend: str | None) -> str:
    name = (backend or "").strip()
    return COMPANIES.get(name.lower()) or COMPANIES.get(name.lower().split("-")[0]) or name


def who(backend: str | None, model: str | None, ran_on: str | None = None) -> str:
    """ "Codex · Astra"; the company alone when no model is named. A job moved to another model says both."""
    asked, runs = model_words(model), model_words(ran_on)
    if not (backend or "").strip() and runs:  # the bridge picked the model: its family says whose it is
        backend = next((home for home, families in HOMES.items() if set(families) & set(runs.lower().split())), None)
    moved = f"{runs} (asked for {asked})" if asked and runs and runs != asked else ""
    return " · ".join(part for part in (company(backend), moved or asked or runs) if part)


# What the bridge's progress line says that the task's row does too: its state and time, its pool, its refusal's code.
_SAID = re.compile(r"(?:queued|running|completed|failed|cancelled|timed out|timed_out)(?: \d[\dhms]*)?"
                   r"|[a-z]+(?:_[a-z]+)* \([A-Z_]+\)|agy_gemini|agy_claude_gpt")


def tidy(detail: str, said: Collection[str | None], model: str | None) -> str:
    """A bridge job's progress line without what its row says already: `said`, its state, its time and its model. ""
    for its whole report, which opening the row shows in words."""
    line = " ".join(detail.split())
    if line.startswith("{"):
        return ""

    def repeats(part: str) -> bool:
        return part in said or part in COMPANIES or _SAID.fullmatch(part) is not None or part.endswith("'s default model") \
            or part.startswith(("requested ", "starting ", "running codex", "running agy")) \
            or bool(model) and (part == model or model_words(part) == model_words(model) != "")

    return " · ".join(part for part in line.split(" · ") if not repeats(part))


@dataclass(frozen=True)
class Launch:
    task: str
    who: str
    edits: bool
    folder: str
    prompt: str
    more: tuple[str, ...] = ()  # what else the call gives, said in the question so that nothing is hidden


def read(tool_input: Any) -> Launch | None:
    """A call of the bridge's `run`; None when it is not one that can be put in words."""
    if not isinstance(tool_input, dict):
        return None
    given = {key: value for key, value in tool_input.items() if isinstance(value, str)}
    asked = next((line.strip() for line in given.get("prompt", "").splitlines() if line.strip()), "")
    task = given.get("label", "").strip() or asked or ("Review the change" if tool_input.get("review") else "")
    if len(task) > TASK_CHARS:
        task = task[:TASK_CHARS - 1].rstrip() + "…"
    resumed = "goes on with an earlier one" if given.get("resume_from") else ""
    said = {"backend", "model", "mode", "cwd", "prompt", "label", "wait_seconds", "response_file", "parent_run", "kind", "size"}
    more = tuple(f"{key.replace('_', ' ')}: {value}" for key, value in tool_input.items()
                 if key not in said and value not in (None, False, "", [], {}))
    return Launch(task, who(given.get("backend"), given.get("model")) or resumed or (
        "abc picks the model" if given.get("kind") else ""),
                  given.get("mode", "").lower() not in ("", "read_only"), given.get("cwd", ""),
                  given.get("prompt", ""), more)


def step_words(tool: str, tool_input: Any) -> tuple[str, str, str] | None:
    """Name, what is in its brackets and who does it, for a step that starts an agent: through the bridge, or the
    agent's own sub-agent. None for any other step."""
    if is_launch(tool):
        launch = read(tool_input)
        return ("Agent", launch.task, launch.who) if launch is not None else None
    if tool in ("Agent", "Task") and isinstance(tool_input, dict) and isinstance(tool_input.get("description"), str):
        model = tool_input.get("model")
        return "Agent", tool_input["description"], who("claude", model if isinstance(model, str) else None)
    return None


_READS_ONLY = {"backend", "model", "prompt", "label", "mode", "effort", "cwd", "review", "fast", "wait_seconds",
               "timeout_seconds", "response_file", "parent_run", "kind", "size"}


def unasked(request: ApprovalRequested, folder: str) -> str | None:
    """The answer to give for the owner, or None to ask: a new sub-agent that only reads, in the session's own folder,
    starts without a question, as Claude Code's own sub-agents do. One that can change files, goes on with an earlier
    job, reaches another folder or is asked for with an option not known here is put to the owner."""
    given = request.input
    if not is_launch(request.tool) or request.parent_id is not None or not isinstance(given, dict):
        return None
    if any(value not in (None, False, "", [], {}) and key not in _READS_ONLY for key, value in given.items()):
        return None
    if given.get("mode") not in (None, "", "read_only"):
        return None
    cwd = given.get("cwd")
    if cwd:
        home = os.path.normcase(os.path.abspath(folder))  # text only: no disk is read for a path not yet allowed
        there = os.path.normcase(os.path.abspath(os.path.join(home, cwd))) if isinstance(cwd, str) else ""
        if there != home and not there.startswith(home.rstrip(os.sep) + os.sep):
            return None
    return next((option.id for option in request.options if option.kind == "allow_once"), None)


def asked(request: ApprovalRequested) -> ApprovalRequested:
    """The question for a launch in plain words, its whole prompt under it; any other question as it came."""
    launch = read(request.input) if is_launch(request.tool) else None
    if launch is None:
        return request
    agent = launch.who or "sub-agent"
    does = "can change files" if launch.edits else "reads only, changes nothing"
    options = tuple(replace(o, wording=o.wording.replace("any agent-bridge run", "starting agents like this one"))
                    for o in request.options)
    return replace(request, heading=f"Start an agent: {agent}", about=" · ".join(p for p in (does, launch.folder) if p),
                   detail="\n\n".join(p for p in (launch.prompt or launch.task, "\n".join(launch.more)) if p),
                   question="Do you want to start it?", options=options)

"""The `abc-tools` MCP server: `inspect` and `recall` over stdio, apart from the bridge's.

Started as `python -I -m agent_bridge.toolsvc`, with:

- `ABC_TOOLS_ROOT` (required): the session's project folder. The tools read nothing outside it. Without it the
  server does not start.
- `ABC_TOOLS_SESSION`: the session id, a plain name. `recall` reads only that session's results. Without it
  `recall` refuses.
- `ABC_TOOLS_OFFER`: the tools to offer, by name, comma separated (not set: both; set but empty: none). A tool
  left out is not listed and is refused if called.
- `AGENT_BRIDGE_STATE_DIR`: the state folder (`config.state_dir_from_env`). The server writes only there.
- `ABC_TOOLS_SESSION_FILE`: a file in the state folder holding the current session id (its newest value,
  `launch.read_newest`), read at each call; when set it is used in place of `ABC_TOOLS_SESSION`
  (`results.Store.current`).
- `ABC_TOOLS_DENY_FILE`: a launch file in the state folder with the user's own read-deny rules as absolute path
  patterns (`gate.load_deny`), read at each call: `inspect` refuses what they match, and `recall` a stored result
  they match; `inspect` refuses everything when abc says it could not resolve the rules (`off`), and a tool they
  now name is refused whole (`refuse`). When the variable is set and the file cannot be read, both refuse every call.
- `ABC_TOOLS_COUNTS`: `off` when abc's tracing is off: no counts line is written (`results.Store.count`).

Approval: `inspect` and `recall` are marked read-only and may be approved in advance; they read files only through
the gate and never start a process.

Results are plain text. Each call adds one line of counts (`results.Store.count`).
"""

from __future__ import annotations

import contextvars
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_bridge.config import state_dir_from_env
from agent_bridge.toolsvc import text as tx
from agent_bridge.toolsvc.gate import Gate, Refused, load_deny
from agent_bridge.toolsvc.looks import inspect_one
from agent_bridge.toolsvc.results import Store, kinds, recall
from agent_bridge.toolsvc.searcher import Searcher

TOOLS = ("inspect", "recall")
READ_TOTAL = 30_000  # characters the reads of one call may return, all requests together
MAX_REQUESTS = 30
RULE_REFUSED = ("the user's Claude Code permission rules now deny or ask about this tool, so abc refuses it here; "
                "the CLI's own tools follow those rules")
RULES_OFF = "abc could not resolve the user's Claude Code permission rules again ({why}), so nothing is shown"

INSPECT = (
    "Read just the parts of project files you need, several looks per call. Each request: a file's lines "
    "(start/end; a negative start counts from the end); a search (find: text, or regex=true) in a file or folder, "
    "with context lines; a symbol (def/class/function by name, Outer.Name for a method; Python, JS/TS, Go, Rust), "
    "returned whole; or a folder's entries (glob filters the files below it). Lines are numbered; anything left "
    "out is named, with how to ask for it. Secrets files are never shown."
)
RECALL = (
    "Bring back an exact part of a result stored earlier in this session (such as a shortened command output), by "
    "id or the path in its note: a line range or a search. No id lists what is stored."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Look(_Strict):
    path: str = Field(".", description="File or folder, from the project folder.")
    start: int | None = Field(None, description="First line; negative counts from the end.")
    end: int | None = None
    col: int | None = Field(None, ge=1)
    find: str | None = None
    regex: bool = False
    context: int | None = Field(None, ge=0, le=20)
    symbol: str | None = None
    glob: str | None = Field(None, description="e.g. **/*.py")
    limit: int | None = Field(None, ge=1, le=1000, description="Most matches or entries shown.")


class RecallArgs(_Strict):
    id: str | None = None
    start: int | None = None
    end: int | None = None
    col: int | None = Field(None, ge=1)
    find: str | None = None
    regex: bool = False
    context: int | None = Field(None, ge=0, le=20)
    limit: int | None = Field(None, ge=1, le=1000)


class InspectArgs(_Strict):
    requests: list[Look] = Field(min_length=1, max_length=MAX_REQUESTS)


# Limits the server checks on every call (the model refuses extra fields too), so the schema need not carry them.
_CHECKED_HERE = frozenset({"additionalProperties", "minimum", "maximum", "minLength", "minItems", "maxItems"})


def compact_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema with every `$ref` put in place, and no titles, null branches, null defaults or
    limits the server checks itself: fewer tokens on every session start, and the server still refuses whatever
    the model does not allow."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _CHECKED_HERE or key == "title" or (key == "default" and value is None):
                continue
            if key == "properties":
                out[key] = {name: walk(prop) for name, prop in value.items()}
                continue
            out[key] = walk(value)
        branches = out.get("anyOf")
        if isinstance(branches, list):
            kept = [b for b in branches if b != {"type": "null"}]
            if len(kept) == 1:
                del out["anyOf"]
                out = {**kept[0], **out}
        return out

    return walk(raw)


def offered_tools(raw: str | None) -> tuple[str, ...]:
    """The tools `ABC_TOOLS_OFFER` names; both only when it is not set at all (set but empty: none)."""
    if raw is None:
        return TOOLS
    names = [name.strip().lower() for name in raw.split(",") if name.strip()]
    for name in names:
        if name not in TOOLS:
            print(f"abc-tools: ABC_TOOLS_OFFER names an unknown tool, left out: {name}", file=sys.stderr)
    return tuple(name for name in TOOLS if name in names)


_STORE: contextvars.ContextVar[Store | None] = contextvars.ContextVar("abc_tools_store")
_GATE: contextvars.ContextVar[Gate | None] = contextvars.ContextVar("abc_tools_gate")
_DENY_ERROR: contextvars.ContextVar[str | None] = contextvars.ContextVar("abc_tools_deny_error")


class Service:
    def __init__(self, root: Path, state_dir: Path, session: str | None, offer: tuple[str, ...],
                 session_file: str | None = None, deny_file: str | None = None, counts: bool = True) -> None:
        self.state_dir = state_dir
        self.counts = counts  # off (`ABC_TOOLS_COUNTS`, tracing off): no counts line is written
        self.base_gate = Gate(root, hidden=(state_dir,))  # abc's state folder, should it lie in the project
        self.base_store = Store(state_dir, session, session_file)
        self.deny_file = deny_file
        self.offer = offer
        self.searcher = Searcher(tx.SCAN_CHARS)

    # --- the tool list ---------------------------------------------------------------------------------

    def tools(self) -> list[types.Tool]:
        read_only = types.ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                          open_world_hint=False)
        table = {"inspect": (INSPECT, InspectArgs), "recall": (RECALL, RecallArgs)}
        return [types.Tool(name=name, description=table[name][0], input_schema=compact_schema(table[name][1]),
                           annotations=read_only) for name in self.offer]

    # --- one call --------------------------------------------------------------------------------------

    # Each call works with the session id and the user's deny rules as they are when it starts: read here, held in
    # context variables (which reach the threads and tasks the call starts), so calls running at once never mix.
    @property
    def store(self) -> Store:
        return _STORE.get(None) or self.base_store

    @property
    def gate(self) -> Gate:
        return _GATE.get(None) or self.base_gate

    def _deny_error(self) -> str | None:
        return _DENY_ERROR.get(None)

    def _blocked(self, tool: str) -> str | None:
        """Why `tool` refuses this call under the user's rules as abc last resolved them, else None: the deny file
        cannot be read (both tools), abc could not resolve the rules again (`inspect`), or the rules now deny or ask
        about the tool."""
        error = self._deny_error()
        if error:
            return error
        deny = self.gate.deny
        if deny is None:
            return None
        if tool in deny.refuse:
            return RULE_REFUSED
        if tool == "inspect" and deny.off:
            return RULES_OFF.format(why=deny.off)
        return None

    def _begin(self) -> None:
        _STORE.set(self.base_store.current())
        _DENY_ERROR.set(None)
        if self.deny_file is None:
            _GATE.set(self.base_gate)
            return
        try:
            _GATE.set(self.base_gate.with_deny(load_deny(self.state_dir, self.deny_file)))
        except Refused as exc:
            _GATE.set(self.base_gate.with_deny(None))
            _DENY_ERROR.set(str(exc))

    async def call(self, name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
        self._begin()
        if name not in self.offer:
            return _error(f"no tool named {name} is offered here")
        model = {"inspect": InspectArgs, "recall": RecallArgs}
        try:
            args = model[name].model_validate(arguments or {})
        except ValidationError as exc:
            return _error(_invalid(exc))
        started = time.monotonic()
        try:
            text, counts, is_error = await getattr(self, f"_{name}")(args)
        except Exception as exc:  # noqa: BLE001 - said by its kind only: its message may hold a path
            text, counts, is_error = f"{name} failed ({type(exc).__name__})", {"failed": 1}, True
        counts = {"tool": name, **counts, "returned": len(text), "ms": int((time.monotonic() - started) * 1000)}
        if self.counts:
            self.store.count(counts)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)

    async def _inspect(self, args: InspectArgs) -> tuple[str, dict[str, Any], bool]:
        blocked = self._blocked("inspect")
        if blocked:  # fail closed: without the user's rules nothing is shown
            return f"inspect: {blocked}", {"requests": len(args.requests), "failed": len(args.requests)}, True
        budget = tx.Budget(READ_TOTAL)
        sections = await anyio.to_thread.run_sync(
            lambda: [inspect_one(self.gate, look, budget, f"{i}.", self.searcher)
                     for i, look in enumerate(args.requests, 1)])
        text = "\n\n".join(section.text for section in sections)
        if budget.reached:
            text += (f"\n\n[this result reached its limit of {READ_TOTAL:,} characters; ask for what was left out "
                     f"in another call]")
        counts = {"requests": len(sections), "kinds": kinds(Counter(s.kind for s in sections)),
                  "asked": sum(s.asked for s in sections), "whole": sum(s.whole for s in sections),
                  "shortened": any(s.cut for s in sections), "failed": sum(s.failed for s in sections)}
        return text, counts, False

    async def _recall(self, args: RecallArgs) -> tuple[str, dict[str, Any], bool]:
        blocked = self._blocked("recall")
        if blocked:
            return f"recall: {blocked}", {"requests": 1, "kinds": {"recall": 1}, "failed": 1}, True
        budget = tx.Budget(READ_TOTAL)
        deny = self.gate.deny
        try:
            text, info = await anyio.to_thread.run_sync(
                lambda: recall(self.store, args, budget, "1.", self.searcher, deny=deny))
        except Exception as exc:  # noqa: BLE001
            why = _why(exc)
            return f"recall: {why}", {"requests": 1, "kinds": {"recall": 1}, "failed": 1}, True
        counts = {"requests": 1, "kinds": {info["kind"]: 1}, "asked": info["asked"], "whole": info["whole"],
                  "shortened": info["cut"], "recalled": info["recalled"], "failed": 0}
        if info.get("recalled_key") is not None:
            counts["recalled_key"] = info["recalled_key"]
        return text, counts, False

def _why(exc: BaseException) -> str:
    """Words for a failed read: the reason when it is one of ours, else only the kind (a message may hold a path)."""
    if isinstance(exc, tx.TooLong):
        return tx.too_long(exc)
    if isinstance(exc, (Refused, ValueError, tx.Unavailable)):
        return str(exc)
    return f"could not be read ({type(exc).__name__})"


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _invalid(exc: ValidationError) -> str:
    problems = []
    for error in exc.errors()[:5]:
        where = ".".join(str(part) for part in error["loc"]) or "arguments"
        problems.append(f"{where}: {error['msg']}")
    return "invalid arguments: " + "; ".join(problems)


def create_server(service: Service) -> Server[Any]:
    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=service.tools())

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await service.call(params.name, params.arguments)

    return Server("abc-tools", version="1", on_list_tools=list_tools, on_call_tool=call_tool)


def service_from_env() -> Service:
    root = os.environ.get("ABC_TOOLS_ROOT", "").strip()
    if not root:
        raise SystemExit("abc-tools: ABC_TOOLS_ROOT (the session's project folder) is not set")
    try:
        path = Path(root)
        if not path.is_absolute():
            raise SystemExit("abc-tools: ABC_TOOLS_ROOT must be an absolute path")
        session = os.environ.get("ABC_TOOLS_SESSION", "").strip() or None
        service = Service(path, state_dir_from_env(), session, offered_tools(os.environ.get("ABC_TOOLS_OFFER")),
                          session_file=os.environ.get("ABC_TOOLS_SESSION_FILE", "").strip() or None,
                          deny_file=os.environ.get("ABC_TOOLS_DENY_FILE", "").strip() or None,
                          counts=os.environ.get("ABC_TOOLS_COUNTS", "").strip().lower() != "off")
    except OSError as exc:
        raise SystemExit(f"abc-tools: ABC_TOOLS_ROOT is not a folder that can be read ({type(exc).__name__})") from None
    if session and service.base_store.session is None and not service.base_store.session_file:
        print("abc-tools: ABC_TOOLS_SESSION is not a plain name; recall will refuse", file=sys.stderr)
    return service


def main() -> None:
    service = service_from_env()
    server = create_server(service)

    async def serve() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    try:
        anyio.run(serve)
    finally:
        service.searcher.stop()

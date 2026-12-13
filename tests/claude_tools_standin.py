"""A stand-in for `claude` in the tests of abc's tool server: plays a fixture as `chat_standin.py` does, and answers
abc's arguments as the real CLI would.

Usage: python claude_tools_standin.py <fixture.jsonl> <log.jsonl> [the claude arguments ...]

- Nothing after a `--` is read as a flag.
- A server named `abc-tools` in `--mcp-config` is reported in the fixture's `init` lines as connected, the tools its
  `ABC_TOOLS_OFFER` names listed, unless a `--disallowedTools` value names one (then that tool is left out).
- A `can_use_tool` request of the fixture for a tool that `--allowedTools` approves and no `--disallowedTools`
  names is not sent, nor the answer the fixture expects to it: the tool runs without asking, and the log says so
  (`{"k": "ran", "tool": ...}`).
- A `get_usage` request from abc (the limits, which abc's record reads at a session's start) is answered whenever it
  comes, with no windows, as the real CLI answers it at any time, and is logged (`{"k": "usage_read"}`); the
  fixture's steps are not taken by it.
- A pause of `SNAP` seconds logs the current values of the files named in abc-tools' environment
  (`ABC_TOOLS_SESSION_FILE`, `ABC_TOOLS_DENY_FILE`: their newest files, `launch.newest`) at that moment
  (`{"k": "snap", ...}`).
- A pause of `HOLD` seconds opens the session pointer's newest file and holds it open to the end, sharing reading
  only (on Windows: no one may write, rename or delete it meanwhile), as a scanner or reader can (`{"k": "held"}`).
- A pause of `RECALL` seconds starts abc-tools exactly as its `--mcp-config` entry says, as Claude Code would, and
  calls `recall` through it twice: with no id, then `{"id": "toolu_one", "start": 100, "end": 101}`; it logs both
  texts (`{"k": "recall", "listed": ..., "one": ...}`).
- A pause of `LOCK` seconds denies the user, by an access rule on the session pointer's folder (Windows `icacls`),
  making files or folders in it, as a security tool or a mistaken permission change can: no new file can be made
  there, while the files already in it can still be written and removed (`{"k": "locked", "folder": ...}`).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

SNAP = 0.0101
HOLD = 0.0102
RECALL = 0.0103
LOCK = 0.0104
SERVER = "abc-tools"


def _values(words: list[str], names: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    taking = False
    for word in words:
        name, eq, value = word.partition("=")
        if name in names:
            taking = not eq
            if eq:
                out += [v for v in value.split(",") if v]
        elif taking and not word.startswith("-"):
            out += [v for v in word.split(",") if v]
        else:
            taking = False
    return out


def main() -> int:
    fixture, log_path, *argv = sys.argv[1:]
    words = argv[:argv.index("--")] if "--" in argv else argv
    approved = set(_values(words, ("--allowedTools", "--allowed-tools")))
    denied = set(_values(words, ("--disallowedTools", "--disallowed-tools")))
    server_env: dict[str, str] = {}
    server_entry: dict[str, object] = {}
    for config in [word.partition("=")[2] for word in words if word.startswith("--mcp-config=")]:
        entry = json.loads(config).get("mcpServers", {}).get(SERVER)
        if isinstance(entry, dict):
            server_env = entry.get("env") or {}
            server_entry = entry
    offered = [tool for tool in server_env.get("ABC_TOOLS_OFFER", "").split(",") if tool]
    tools = [f"mcp__{SERVER}__{tool}" for tool in offered]
    tools = [tool for tool in tools if tool not in denied and f"mcp__{SERVER}" not in denied]

    log = open(log_path, "a", encoding="utf-8")

    def note(**rec: object) -> None:
        log.write(json.dumps(rec) + "\n")
        log.flush()

    steps = []
    skip_answer = False
    for line in Path(fixture).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        step = json.loads(line)
        if skip_answer:
            skip_answer = False
            if step.get("dir") == "out" and step.get("msg", {}).get("type") == "control_response":
                continue  # the answer to a request that is never sent
        msg = step.get("msg") if isinstance(step.get("msg"), dict) else {}
        if step.get("dir") == "in" and msg.get("subtype") == "init" and server_env:
            msg = dict(msg, mcp_servers=[*msg.get("mcp_servers", []), {"name": SERVER, "status": "connected"}],
                       tools=[*msg.get("tools", []), *tools])
            step = dict(step, msg=msg)
        request = msg.get("request") if isinstance(msg.get("request"), dict) else {}
        if step.get("dir") == "in" and request.get("subtype") == "can_use_tool":
            tool = request.get("tool_name")
            if tool in approved and tool not in denied:
                note(k="ran", tool=tool)
                skip_answer = True
                continue
        steps.append(step)
    played = Path(log_path).parent / "fixture.played.jsonl"  # beside the log, in the test's own folder
    played.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")

    real_sleep = time.sleep

    held: list[object] = []

    def sleep(seconds: float) -> None:
        from agent_bridge.toolsvc import launch

        if seconds == HOLD:
            held.append(_hold(launch.newest(Path(server_env["ABC_TOOLS_SESSION_FILE"]))))
            note(k="held")
            return
        if seconds == LOCK:
            folder = Path(server_env["ABC_TOOLS_SESSION_FILE"]).parent
            lock(folder)
            note(k="locked", folder=str(folder))
            return
        if seconds == RECALL:
            import asyncio

            listed, one = asyncio.run(_recall(server_entry))
            note(k="recall", listed=listed, one=one)
            return
        if seconds != SNAP:
            real_sleep(seconds)
            return
        read = {}
        for key in ("ABC_TOOLS_SESSION_FILE", "ABC_TOOLS_DENY_FILE"):
            path = server_env.get(key)
            try:
                read[key] = launch.newest(Path(path)).read_text(encoding="utf-8") if path else None
            except OSError:
                read[key] = None
        note(k="snap", **read)

    time.sleep = sleep

    out = sys.stdout.buffer
    given = sys.stdin.buffer

    class Input:
        """abc's lines, a `get_usage` among them answered here and not passed on."""

        def readline(self) -> bytes:
            while True:
                raw = given.readline()
                try:
                    got = json.loads(raw) if raw else None
                except ValueError:
                    return raw
                request = got.get("request") if isinstance(got, dict) else None
                if not (got.get("type") == "control_request" and isinstance(request, dict)
                        and request.get("subtype") == "get_usage"):
                    return raw
                note(k="usage_read")
                body = {"rate_limits_available": True, "rate_limits": {"limits": []}}
                out.write((json.dumps({"type": "control_response", "response": {
                    "subtype": "success", "request_id": got.get("request_id"), "response": body}}) + "\n").encode())
                out.flush()

    class Stdin:
        buffer = Input()

    sys.stdin = Stdin()  # type: ignore[assignment]
    sys.path.insert(0, str(Path(__file__).parent))
    import chat_standin

    sys.argv = [sys.argv[0], str(played), log_path, *argv]
    return chat_standin.main()


def lock(folder: Path) -> None:
    """No new file or folder may be made in `folder` by this user (an explicit deny rule on it alone, not passed on
    to what is in it); `unlock` takes the rule away."""
    import subprocess

    subprocess.run(["icacls", str(folder), "/deny", f"{os.environ['USERNAME']}:(WD,AD)"], check=True,
                   capture_output=True)


def unlock(folder: Path) -> None:
    import subprocess

    subprocess.run(["icacls", str(folder), "/remove:d", os.environ["USERNAME"]], check=False, capture_output=True)


def _hold(path: Path) -> object:
    """`path` held open for reading, sharing reading only (Windows); elsewhere simply open."""
    if sys.platform != "win32":
        return open(path, "rb")  # noqa: SIM115 - held to the end on purpose
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    handle = k.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0, None)  # GENERIC_READ, FILE_SHARE_READ, existing
    if handle in (None, -1, 2**64 - 1, 2**32 - 1):
        raise OSError(f"could not hold {path}")
    return handle


async def _recall(entry: dict[str, object]) -> tuple[str, str]:
    """`recall` called through abc-tools started as `entry` says, as Claude Code starts an MCP server."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ABC_")}
    env.update(entry.get("env") or {})  # type: ignore[arg-type]
    args = list(entry["args"])  # type: ignore[call-overload]
    params = StdioServerParameters(command=str(entry["command"]), args=args, env=env, cwd=env.get("ABC_TOOLS_ROOT"))
    texts = []
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            await client.initialize()
            for arguments in ({}, {"id": "toolu_one", "start": 100, "end": 101}):
                result = await client.call_tool("recall", arguments)
                texts.append("\n".join(part.text for part in result.content if part.type == "text"))
    return texts[0], texts[1]


if __name__ == "__main__":
    sys.exit(main())

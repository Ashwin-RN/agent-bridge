"""What abc gives each session it starts to run the `abc-tools` server (`server.py`), per session, at launch.

Nothing here writes a CLI's own config: Claude Code gets the server as `--mcp-config` JSON on its command line
(`claude_mcp_config`), Codex in the `config` of each `thread/start` and `thread/resume` beside the bridge's server
(`codex_config`). Both offer only `OFFER`, the two tools that only look; `execute` and `batch` are not offered on
either route here. The two are approved in advance by their full names only (`claude_names`; Codex's per-tool
`approval_mode`), never by the server's name or a pattern, so no other tool gains approval.

The server's environment: `ABC_TOOLS_ROOT` the session's folder, `ABC_TOOLS_OFFER` the two tools,
`AGENT_BRIDGE_STATE_DIR` the state folder (absolute, `state_dir_of`), and two files abc keeps for the launch in
`<state>/tools/<launch id>/` (`LaunchFiles`):

- `ABC_TOOLS_SESSION_FILE` (`session.txt`): the current results id, which the server reads at each call. abc writes
  it whenever the session the window shows changes: at the start when the id is known, once the route reports the
  session's real id (`--continue`, a resume by name, Codex's thread id), on Claude Code's `/clear` and on a session
  switch in the window. Empty: no current session, and the server keeps and recalls nothing. So a conversation
  recalls only its own results, and a session reopened by its id recalls those of its earlier runs. Two windows on
  the same session share them.
- `ABC_TOOLS_DENY_FILE` (`deny.json`): the user's own read-deny rules as absolute patterns, why `inspect` refuses
  every read, and the tools refused whole (`ClaudePolicy.deny_content` on Claude Code, rewritten before each turn;
  an empty list on Codex, which has no read rules per path). The server refuses every call of both tools when it is
  missing or cannot be read, so abc writes it before the session starts.

Neither is changed in place (`write_newest`): each value is a new file, `session.<n>.txt`, and a reader takes the
highest number (`newest`, `read_newest`). A program holding the current file open cannot keep a new value from
taking effect. When a new value cannot be written, every older one is emptied or removed where it can be (`blank`),
so the server knows nothing rather than something old; `PointerStale` says when even that failed. Before anything is
made, written or removed, the launch folder's real place must be exactly `<real state>/tools/<launch id>`
(`OutsideState` otherwise, and the session gets no server).

The Codex hook is told the launch's folder (`LAUNCH_ENV`, in the Codex process's environment; the hook's command,
which the user trusted, stays the same text). It keeps each result under Codex's own session id, and its note names
`recall` only when that id is the current one and abc has marked the server as connected (`RECALL_FLAG`); otherwise
it names the file. Variables of these names that abc itself inherited are never passed on (`clean_env`).
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SERVER = "abc-tools"  # the server's name on both routes
OFFER = ("inspect", "recall")  # the tools offered: those that only look
MODULE = "agent_bridge.toolsvc"
RESULTS_ENV = "ABC_RESULTS_SESSION"  # an earlier name for the results id; never passed on (`clean_env`)
LAUNCH_ENV = "ABC_RESULTS_LAUNCH"  # the launch's folder (`LaunchFiles.folder`), in the Codex process's environment
RUN_ENV = "ABC_RESULTS_RUN"  # the window's launch id (`launch_id`), in the Codex process's environment, for counts
# Tracing off (`SessionOptions.tracing`): `COUNTS_OFF` in the Codex process's environment, so the results hook writes
# no counts line, and in the tool server's (`TOOLS_COUNTS_ENV`), so it writes none either.
COUNTS_ENV = "ABC_RESULTS_COUNTS"
TOOLS_COUNTS_ENV = "ABC_TOOLS_COUNTS"
COUNTS_OFF = "off"
SESSION_FILE_ENV = "ABC_TOOLS_SESSION_FILE"
DENY_FILE_ENV = "ABC_TOOLS_DENY_FILE"
TOOLS_DIR = "tools"  # under the state folder: one folder per launch
SESSION_FILE = "session.txt"
DENY_FILE = "deny.json"
RECALL_FLAG = "recall.on"  # in the launch's folder while the route reports the server connected (Codex)
_UUID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def is_results_id(value: object) -> bool:
    return isinstance(value, str) and bool(_UUID.fullmatch(value))


def launch_key(launch_id: object) -> int | None:
    """The number that stands for a window's launch id in count lines (a hash, under 2**52), so a view can take the
    lines of its own window only; None for anything that is not such an id."""
    if not is_results_id(launch_id):
        return None
    import hashlib

    return int(hashlib.sha256(str(launch_id).lower().encode("utf-8")).hexdigest()[:13], 16)


STATE_ENV = "AGENT_BRIDGE_STATE_DIR"


def state_dir_of(env: Mapping[str, str]) -> Path:
    """The state folder as a child given `env` finds it (`config.state_dir_from_env`'s rule), made absolute."""
    raw = next((value for key, value in env.items() if key.upper() == STATE_ENV), "").strip()
    path = Path(raw).expanduser() if raw else Path.home() / ".agent-bridge"
    return Path(os.path.abspath(path))


def absolute_state(env: dict[str, str]) -> dict[str, str]:
    """`env` with a relative `AGENT_BRIDGE_STATE_DIR` made absolute, once, against this process's folder: so abc,
    the server and a hook Codex runs in the session's folder all find the same state folder. Changed in place."""
    for key in [key for key in env if key.upper() == STATE_ENV]:
        raw = env[key].strip()
        if raw:
            env[key] = os.path.abspath(os.path.expanduser(raw))
    return env


def clean_env(env: dict[str, str]) -> dict[str, str]:
    """`env` without the variables abc gives its sessions' tool server and hooks (`ABC_TOOLS_*`, `RESULTS_ENV`,
    `LAUNCH_ENV`), whatever their case, so values abc itself inherited never reach a child. Changed in place."""
    for key in list(env):
        upper = key.upper()
        if upper.startswith("ABC_TOOLS_") or upper in (RESULTS_ENV, LAUNCH_ENV, RUN_ENV, COUNTS_ENV):
            env.pop(key)
    return env


class OutsideState(OSError):
    """A launch folder whose real place is not exactly where abc made it, inside the real state folder: abc then
    makes, writes and removes nothing there."""


class PointerStale(OSError):
    """A launch file could not be written anew, and an earlier value could not be emptied or removed either: the
    server may still read that earlier value."""


class LaunchFiles:
    """The small files one launch keeps for its tool server and hooks, in `<state>/tools/<launch id>/`. Before it
    makes, writes or removes anything, the folder's real place (every link and junction followed) must be exactly
    `<real state>/tools/<launch id>`; else `OutsideState`, and nothing is written there."""

    def __init__(self, state_dir: Path, launch_id: str | None = None) -> None:
        self.state_dir = Path(os.path.abspath(state_dir))
        self.launch_id = launch_id or str(uuid.uuid4())
        self.folder = self.state_dir / TOOLS_DIR / self.launch_id
        self.state_dir.mkdir(parents=True, exist_ok=True)
        real_state = self.state_dir.resolve(strict=True)
        self._real = real_state / TOOLS_DIR / self.launch_id
        for path, real in ((self.state_dir / TOOLS_DIR, real_state / TOOLS_DIR), (self.folder, self._real)):
            _same_place(path, real, may_be_missing=True)
            path.mkdir(exist_ok=True)
            _same_place(path, real)
        self.session_file = self.folder / SESSION_FILE
        self.deny_file = self.folder / DENY_FILE
        self.current: str | None = None
        self.point(None)

    def _check(self) -> None:
        _same_place(self.folder, self._real)

    def point(self, results_id: str | None) -> None:
        """The current results id, written as a new file (empty: none). An id that is not a UUID is taken as none.
        OSError when it cannot be written: every earlier value is then emptied or removed where it can be, and the
        error is `PointerStale` when one could not."""
        self.current = results_id.lower() if is_results_id(results_id) else None
        self._write(self.session_file, self.current or "")

    def write_deny(self, content: Any) -> None:
        """The deny file's new content (a JSON list of patterns, or `gate.load_deny`'s object), as `point` writes."""
        self._write(self.deny_file, json.dumps(content))

    def _write(self, base: Path, text: str) -> None:
        try:
            self._check()  # a folder no longer where it was made: nothing is written there, nor emptied
            write_newest(base, text)
        except OSError as exc:
            if isinstance(exc, OutsideState) or not blank(base):
                raise PointerStale(base.name) from exc
            raise

    def mark_recall(self, on: bool) -> None:
        """Whether the route reports the server connected (`RECALL_FLAG`), for the Codex hook's note."""
        self._check()
        flag = self.folder / RECALL_FLAG
        if on:
            flag.touch()
        else:
            flag.unlink(missing_ok=True)

    def env(self) -> dict[str, str]:
        return {SESSION_FILE_ENV: str(self.session_file), DENY_FILE_ENV: str(self.deny_file)}

    def remove(self) -> None:
        """Takes the launch's files away when the session ends; what cannot be removed is left. Nothing is removed
        when the folder is no longer where it was made."""
        try:
            self._check()
            names = os.listdir(self.folder)
        except OSError:
            return
        for name in names:
            try:
                (self.folder / name).unlink()
            except OSError:
                pass
        try:
            self.folder.rmdir()
        except OSError:
            pass


def _same_place(path: Path, real: Path, *, may_be_missing: bool = False) -> None:
    """`path`'s real place must be `real`, exactly; OutsideState otherwise (a path not there passes when allowed)."""
    try:
        found = path.resolve(strict=True)
    except OSError:
        if may_be_missing and not os.path.lexists(path):
            return
        raise OutsideState(f"{path} cannot be resolved") from None
    if str(found) != str(real):
        raise OutsideState(f"{path} is not where abc made it in its state folder")


# A launch file is never changed in place. Each value is a new file, `<stem>.<n><suffix>`, and a reader takes the one
# with the highest number (a plain `<stem><suffix>` counts as number 0). So a reader or scanner holding the current
# file open cannot keep a new value from taking effect; and a newest file that cannot be read means nothing is known
# (the server then refuses), never an older value.
_DIGITS = 8


def versions(base: Path) -> list[Path]:
    """`base` (when it is there) and its numbered files, lowest number first. OSError when the folder cannot be
    listed."""
    pattern = re.compile(re.escape(base.stem) + r"\.(\d{" + str(_DIGITS) + "})" + re.escape(base.suffix) + "$")
    found: list[tuple[int, Path]] = []
    for name in os.listdir(base.parent):
        match = pattern.fullmatch(name)
        if match:
            found.append((int(match.group(1)), base.parent / name))
        elif name == base.name:
            found.append((0, base))
    return [path for _, path in sorted(found)]


def newest(base: Path) -> Path:
    """The file holding `base`'s current value; OSError when there is none."""
    found = versions(base)
    if not found:
        raise FileNotFoundError(str(base))
    return found[-1]


def write_newest(base: Path, text: str) -> None:
    """`text` as `base`'s next numbered file: written whole beside it first, then given its name (a new one, which
    nothing can hold), then the older values removed where they can be (one left behind is never read again)."""
    older = versions(base)
    number = max((_number(path, base) for path in older), default=0) + 1
    target = base.with_name(f"{base.stem}.{number:0{_DIGITS}d}{base.suffix}")
    temp = base.with_name(f".{base.name}.{uuid.uuid4().hex[:8]}.tmp")
    temp.write_text(text, encoding="utf-8")
    try:
        os.rename(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise
    for path in older:
        try:
            path.unlink()
        except OSError:
            pass


def _number(path: Path, base: Path) -> int:
    return 0 if path.name == base.name else int(path.name[len(base.stem) + 1:len(base.stem) + 1 + _DIGITS])


def blank(base: Path) -> bool:
    """Every value of `base` emptied in place or removed, where it can be: whether none is left holding its text."""
    try:
        found = versions(base)
    except OSError:
        return False
    clean = True
    for path in found:
        try:
            with open(path, "r+b") as fh:
                fh.truncate(0)
            continue
        except OSError:
            pass
        try:
            path.unlink()
        except OSError:
            clean = False
    return clean


def read_newest(state_dir: Path, base: str | os.PathLike[str], cap: int = 1024 * 1024) -> bytes:
    """The current value of a launch file (`newest`), read as `gate.read_state_file` reads a state file: Refused or
    OSError when it is not a plain file in the state folder, or there is none."""
    from agent_bridge.toolsvc.gate import Refused, read_state_file

    path = Path(base)
    if not path.is_absolute():
        raise Refused("it is not an absolute path")
    return read_state_file(state_dir, newest(path), cap)


def launch_folder_of(state_dir: Path, given: str | None) -> Path | None:
    """The launch folder named in `LAUNCH_ENV`, when it is a plain folder at `<state>/tools/<uuid>` (no link on the
    way); else None. For the Codex hook."""
    if not given:
        return None
    try:
        real_state = Path(state_dir).resolve(strict=True)
        path = Path(given)
        if not path.is_absolute() or not is_results_id(path.name):
            return None
        expected = real_state / TOOLS_DIR / path.name.lower()
        if os.path.normcase(str(path.resolve(strict=True))) != os.path.normcase(str(expected)):
            return None
        return expected
    except OSError:
        return None


def server_env(cwd: str, files: LaunchFiles, offer: tuple[str, ...] = OFFER, *, counts: bool = True) -> dict[str, str]:
    """The server's environment. `offer` must name at least one tool: an empty list would mean every tool. Without
    `counts` (tracing off) the server writes no counts line."""
    if not offer or any(tool not in OFFER for tool in offer):
        raise ValueError("abc offers only inspect and recall, and at least one of them")
    return {"ABC_TOOLS_ROOT": os.path.abspath(cwd), "ABC_TOOLS_OFFER": ",".join(offer),
            "AGENT_BRIDGE_STATE_DIR": str(files.state_dir), **files.env(),
            **({} if counts else {TOOLS_COUNTS_ENV: COUNTS_OFF})}


def command(python: str | None = None) -> tuple[str, list[str]]:
    """This Python, isolated (`-I`: the session's folder is not on its import path), running the server."""
    return python or sys.executable, ["-I", "-m", MODULE]


def claude_names() -> tuple[str, ...]:
    """The two tools' full names in Claude Code: `mcp__<server>__<tool>`."""
    return tuple(f"mcp__{SERVER}__{tool}" for tool in OFFER)


def claude_mcp_config(cwd: str, files: LaunchFiles, *, python: str | None = None,
                      offer: tuple[str, ...] = OFFER, counts: bool = True) -> str:
    """The `--mcp-config` JSON: the server alone, loaded at the start (`alwaysLoad`: its two tools are in the
    model's list from the first call, not found through ToolSearch first). Given beside the user's own servers,
    not in place of them."""
    exe, args = command(python)
    server: dict[str, Any] = {"type": "stdio", "command": exe, "args": args,
                              "env": server_env(cwd, files, offer, counts=counts), "alwaysLoad": True}
    return json.dumps({"mcpServers": {SERVER: server}}, separators=(",", ":"))


def codex_config(cwd: str, files: LaunchFiles, *, python: str | None = None, counts: bool = True) -> dict[str, Any]:
    """The `mcp_servers` entry of a `thread/start` config: the server, its environment (Codex gives an MCP server
    only the variables named here, and drops a launch override for a server a thread's config also names), and the
    two tools approved in advance by name."""
    exe, args = command(python)
    return {SERVER: {"command": exe, "args": args, "env": server_env(cwd, files, counts=counts),
                     "tools": {tool: {"approval_mode": "approve"} for tool in OFFER}}}

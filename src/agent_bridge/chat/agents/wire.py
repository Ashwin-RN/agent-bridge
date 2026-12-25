"""What the command and the window's server share: the variables, the limits and the exchange. Standard library only.

The exchange is one request and one reply per connection, each one line of UTF-8 JSON:

    -> {"v": 1, "token": "...", "op": "start", "cwd": "...", "args": {...}}
    <- {"ok": true, "text": "...", "data": {...}}     or     {"ok": false, "error": "...", "code": 1}

The address is tagged with its transport (`tcp:127.0.0.1:PORT`), so another one (a named pipe) can be added later
without changing what the lead is given. The address and the token reach the lead's process only through its
environment (`ADDR_ENV`, `TOKEN_ENV`); nothing here writes them anywhere.

A lead whose sandbox keeps it off the loopback (NVIDIA's route runs its shell in Windows' container sandbox) drops its
request as a file in the folder `DROP_ENV` names, in the working folder the sandbox lets it write, and the window's
reply comes as a file beside it: `<id>.req` in, `<id>.res` out, each written whole under another name first. It is
tried only when the loopback cannot be reached at all.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import time
from pathlib import Path
from typing import Any

VERSION = 1
ADDR_ENV = "ABC_AGENT_ADDR"
TOKEN_ENV = "ABC_AGENT_TOKEN"
DROP_ENV = "ABC_AGENT_DROP"
WINDOW_ENV = (ADDR_ENV, TOKEN_ENV, DROP_ENV)  # a lead's
PASS_ENV = ("ABC_TOOL_ADDR", "ABC_TOOL_PASS", "ABC_TOOL_DROP")  # the same three for a job, whose pass is for `abc tool` alone
DROP_FOLDER = ".abc-agent"  # in the window's folder; holds the folder DROP_ENV names
# Set in a job's own environment (with the two above set empty): a job cannot start or manage jobs.
JOB_ENV = "ABC_AGENT_JOB"

MAX_REQUEST = 1024 * 1024  # bytes of one request line: a brief of about a megabyte at most
MAX_REPLY = 8 * 1024 * 1024  # bytes of one reply line the command reads
READ_SECONDS = 10.0  # how long the server waits for a request line once a connection is open
MAX_WAIT = 600.0  # the most `abc agent read --wait` waits, in seconds
CONNECT_SECONDS = 1.0  # a loopback connect takes milliseconds: one held this long is a sandbox's
DROP_POLL = 0.05  # how often the command looks for the window's reply file


class WireError(Exception):
    """The window could not be reached, or its reply could not be read. The message is fit to show."""


def parse_address(address: str) -> tuple[str, int]:
    """(host, port) of a `tcp:HOST:PORT` address. Raises `WireError` for any other."""
    scheme, _, rest = address.partition(":")
    host, _, port = rest.rpartition(":")
    try:
        number = int(port)
    except ValueError:
        number = 0
    if scheme != "tcp" or host not in ("127.0.0.1", "::1", "localhost") or not 0 < number < 65536:
        raise WireError(f"abc agent: the address {address!r} is not one abc gives (tcp:127.0.0.1:PORT).")
    return host, number


def request(address: str, token: str, op: str, args: dict[str, Any], *, cwd: str, timeout: float,
            drop: str = "") -> dict[str, Any]:
    """Send one request to the window and return its reply: over the loopback, else through the `drop` folder."""
    host, port = parse_address(address)
    line = json.dumps({"v": VERSION, "token": token, "op": op, "cwd": cwd, "args": args},
                      ensure_ascii=False).encode("utf-8") + b"\n"
    if len(line) > MAX_REQUEST:
        raise WireError(f"abc agent: the request is {len(line):,} bytes; the most is {MAX_REQUEST:,}. Give the brief "
                        "in a file the job reads, and a short brief that names it.")
    try:
        conn = socket.create_connection((host, port), timeout=CONNECT_SECONDS)
    except OSError as exc:  # a timeout too
        if not drop:
            raise WireError(f"abc agent: the window could not be reached ({exc}). Is its abc window still "
                            "open?") from exc
        return _reply(_dropped(Path(drop), line, timeout))
    try:
        with conn:
            conn.settimeout(timeout)
            conn.sendall(line)
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_REPLY:
                    raise WireError("abc agent: the window's reply was too long to read.")
                if chunk.endswith(b"\n"):
                    break
    except socket.timeout as exc:
        raise WireError("abc agent: the window did not answer in time.") from exc
    except OSError as exc:
        raise WireError(f"abc agent: the window could not be reached ({exc}). Is its abc window still open?") from exc
    return _reply(b"".join(chunks))


def _dropped(folder: Path, line: bytes, timeout: float) -> bytes:
    """The request as a file in the drop folder, and the reply file the window writes beside it."""
    name = secrets.token_hex(8)
    asked, answered, temp = folder / f"{name}.req", folder / f"{name}.res", folder / f"{name}.tmp"
    deadline = time.monotonic() + timeout
    try:
        temp.write_bytes(line)
        os.replace(temp, asked)
        while not answered.exists():
            if time.monotonic() > deadline:
                asked.unlink(missing_ok=True)
                raise WireError("abc agent: the window did not answer in time.")
            time.sleep(DROP_POLL)
        raw = answered.read_bytes()
        answered.unlink()
    except OSError as exc:
        raise WireError(f"abc agent: the window could not be reached through {folder} ({exc}). Is its abc window "
                        "still open?") from exc
    if len(raw) > MAX_REPLY:
        raise WireError("abc agent: the window's reply was too long to read.")
    return raw


def _reply(raw: bytes) -> dict[str, Any]:
    try:
        reply = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise WireError("abc agent: the window's reply could not be read.") from exc
    if not isinstance(reply, dict):
        raise WireError("abc agent: the window's reply could not be read.")
    return reply

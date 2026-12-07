"""A stand-in for `claude -p --input-format stream-json`: plays one captured session from a fixture.

Usage: python chat_standin.py <fixture.jsonl> <log.jsonl> [the claude arguments ...]

Each fixture line is one step:

- `{"dir": "in", "msg": {...}}`: what Claude sends; written to stdout as one JSON line. A
  `control_response` that answers a request of the adapter carries the adapter's own request id.
- `{"dir": "out", "msg": {...}}`: what the adapter is expected to send next. One stdin line is read
  and logged; a type (and control subtype) that differs is logged as a mismatch. The fixture's
  request id is mapped to the one the adapter used.
- `{"dir": "raw", "line": "..."}`: a line written to stdout as it is (not JSON, say).
- `{"dir": "stderr", "line": "..."}`: a line written to stderr.
- `{"dir": "sleep", "s": 0.2}`: a pause.
- `{"dir": "exit", "code": 3}`: the process ends at once, as a crash would.
- `{"dir": "child"}`: starts a grandchild that sleeps, and logs its pid.
- `{"dir": "hang"}`: stops reading and never exits by itself.

After the last step every further stdin line is logged until stdin closes, then the process exits 0,
as the real CLI does. The log holds the arguments, the environment and every line the adapter wrote.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

WATCHED_ENV = ("CLAUDE_AUTO_BACKGROUND_TASKS", "MCP_PROTOCOL_NEGOTIATION", "CHAT_TEST_EXTRA", "CHAT_TEST_KEEP")


def main() -> int:
    fixture, log_path, *argv = sys.argv[1:]
    steps = [json.loads(line) for line in open(fixture, encoding="utf-8") if line.strip()]
    log = open(log_path, "a", encoding="utf-8")

    def note(**rec: object) -> None:
        log.write(json.dumps(rec) + "\n")
        log.flush()

    note(k="start", argv=argv, cwd=os.getcwd(), env_names=sorted(os.environ),
         env={k: os.environ.get(k) for k in WATCHED_ENV}, pid=os.getpid())
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    ids: dict[str, str] = {}

    def emit(obj: dict) -> None:
        if obj.get("type") == "control_response":
            resp = obj.get("response")
            rid = resp.get("request_id") if isinstance(resp, dict) else None
            if rid in ids:
                obj = dict(obj, response=dict(resp, request_id=ids[rid]))
        stdout.write((json.dumps(obj) + "\n").encode("utf-8"))
        stdout.flush()

    for step in steps:
        d = step["dir"]
        if d == "in":
            emit(step["msg"])
        elif d == "out":
            raw = stdin.readline()
            if not raw:
                note(k="eof", waiting_for=step["msg"].get("type"))
                return 0
            try:
                got = json.loads(raw)
            except ValueError:
                note(k="bad_json", line=raw.decode("utf-8", "replace"))
                continue
            note(k="recv", msg=got)
            want = step["msg"]
            if want.get("type") == "control_request" and got.get("type") == "control_request":
                ids[want["request_id"]] = got.get("request_id")
            if _shape(want) != _shape(got):
                note(k="mismatch", want=_shape(want), got=_shape(got))
        elif d == "raw":
            stdout.write((step["line"] + "\n").encode("utf-8"))
            stdout.flush()
        elif d == "stderr":
            sys.stderr.write(step["line"] + "\n")
            sys.stderr.flush()
        elif d == "sleep":
            time.sleep(float(step["s"]))
        elif d == "exit":
            note(k="exit", code=step["code"])
            stdout.flush()
            os._exit(int(step["code"]))
        elif d == "child":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            note(k="child", pid=child.pid)
        elif d == "hang":
            note(k="hang")
            while True:
                time.sleep(1)
    while True:
        raw = stdin.readline()
        if not raw:
            note(k="eof")
            return 0
        try:
            note(k="recv", msg=json.loads(raw))
        except ValueError:
            note(k="bad_json", line=raw.decode("utf-8", "replace"))


def _shape(msg: dict) -> tuple:
    t = msg.get("type")
    if t == "control_request":
        return (t, (msg.get("request") or {}).get("subtype"))
    return (t,)


if __name__ == "__main__":
    sys.exit(main())

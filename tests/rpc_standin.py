"""A stand-in for a JSON-RPC child process (Codex app-server, agy ACP): plays one fixture.

Usage: python rpc_standin.py <fixture.jsonl> <log.jsonl> [arguments ...]

Each fixture line is one step:

- `{"dir": "in", "msg": {...}}`: what the process sends; written to stdout as one JSON line. A
  response to a client request (an `id` and no `method`) carries the id the client actually used.
- `{"dir": "out", "msg": {...}}`: what the client is expected to send next. One stdin line is read
  and logged. A client request's fixture id is mapped to the id the client used. A client response
  must carry the id of the server request it answers. A line that matches no expected step is logged
  as a mismatch and play goes on. Consecutive `out` steps form a group the client may send in any
  order: each line is matched to the remaining step with the same kind and method (or response id).
- `{"dir": "raw", "line": "..."}`: a line written to stdout as it is (not JSON, say).
- `{"dir": "stderr", "line": "..."}`: a line written to stderr.
- `{"dir": "sleep", "s": 0.2}`: a pause.
- `{"dir": "exit", "code": 3}`: the process ends at once, as a crash would.
- `{"dir": "child"}`: starts a grandchild that sleeps, and logs its pid.
- `{"dir": "hang"}`: stops reading and never exits by itself.

After the last step every further stdin line is logged until stdin closes, then the process exits 0.
The log holds the arguments, the cwd, the environment variable names and every line received.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any


def _key(request_id: Any) -> str:
    return json.dumps(request_id)


def _shape(msg: dict) -> tuple:
    """The kind of a message and what names it: a method, or for a response its id."""
    if "method" in msg:
        return ("request" if msg.get("id") is not None else "notification", msg["method"])
    return ("response", _key(msg.get("id")))


def main() -> int:
    fixture, log_path, *argv = sys.argv[1:]
    steps = [json.loads(line) for line in open(fixture, encoding="utf-8") if line.strip()]
    log = open(log_path, "a", encoding="utf-8")

    def note(**rec: object) -> None:
        log.write(json.dumps(rec) + "\n")
        log.flush()

    note(k="start", argv=argv, cwd=os.getcwd(), env_names=sorted(os.environ), pid=os.getpid())
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    ids: dict[str, Any] = {}  # fixture id of a client request -> the id the client used

    def emit(obj: dict) -> None:
        if "method" not in obj and "id" in obj and _key(obj["id"]) in ids:
            obj = dict(obj, id=ids[_key(obj["id"])])
        stdout.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        stdout.flush()

    def read() -> dict | None | bool:
        """One stdin line as an object; None at the end of input, False for a line that is not JSON."""
        raw = stdin.readline()
        if not raw:
            return None
        try:
            got = json.loads(raw.decode("utf-8"))
        except ValueError:
            note(k="bad_json", line=raw.decode("utf-8", "replace"))
            return False
        note(k="recv", msg=got)
        return got

    i = 0
    while i < len(steps):
        step = steps[i]
        d = step["dir"]
        if d == "out":
            group = []
            while i < len(steps) and steps[i]["dir"] == "out":
                group.append(steps[i]["msg"])
                i += 1
            while group:
                got = read()
                if got is None:
                    note(k="eof", waiting_for=[list(_shape(w)) for w in group])
                    return 0
                if got is False:
                    continue
                want = next((w for w in group if _shape(w) == _shape(got)), None)
                if want is None:
                    want = group[0]
                    note(k="mismatch", want=list(_shape(want)), got=list(_shape(got)))
                group.remove(want)
                if "method" in want and want.get("id") is not None and got.get("id") is not None:
                    ids[_key(want["id"])] = got["id"]
            continue
        i += 1
        if d == "in":
            emit(step["msg"])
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
        if read() is None:
            note(k="eof")
            return 0


if __name__ == "__main__":
    sys.exit(main())

"""A stand-in for `claude -p --input-format stream-json` that takes messages into its running turn.

Usage: python claude_steer_standin.py <steps.json> <log.jsonl> [the claude arguments ...]

`{"read": "user"}` (or a control request's subtype) reads stdin up to that line, answering every other control request
with an empty success; `{"say": {...}}` writes one line; `{"wait": 0.3}` reads and answers for that long. In what is
said, `$1`, `$2`, ... are the uuids of the messages read that had one, in order, and `$request` is the id of the
request read last. After the last step every line is read, answered and logged until stdin closes.
"""

import json
import queue
import sys
import threading
import time


def main() -> int:
    steps = json.load(open(sys.argv[1], encoding="utf-8"))
    log = open(sys.argv[2], "a", encoding="utf-8")
    lines: queue.Queue = queue.Queue()
    names: dict[str, str] = {}

    def pump() -> None:
        for raw in sys.stdin.buffer:
            lines.put(json.loads(raw))
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()

    def say(msg: dict) -> None:
        text = json.dumps(msg)
        for name, value in names.items():
            text = text.replace(f'"{name}"', json.dumps(value))
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def read(timeout: float | None = None) -> dict:
        msg = lines.get(timeout=timeout)
        if msg is None:
            sys.exit(0)
        log.write(json.dumps({"k": "recv", "msg": msg}) + "\n")
        log.flush()
        if msg.get("uuid"):
            names[f"${1 + sum(name[1:].isdigit() for name in names)}"] = msg["uuid"]
        if msg["type"] == "control_request":
            names["$request"] = msg["request_id"]
        return msg

    def answer(msg: dict) -> None:
        if msg["type"] == "control_request":
            say({"type": "control_response",
                 "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}}})

    for step in steps:
        if "say" in step:
            say(step["say"])
        elif "read" in step:
            while True:
                msg = read()
                if step["read"] == (msg["request"]["subtype"] if msg["type"] == "control_request" else msg["type"]):
                    break
                answer(msg)
        else:
            end = time.monotonic() + step["wait"]
            while (left := end - time.monotonic()) > 0:
                try:
                    answer(read(left))
                except queue.Empty:
                    break
    while True:
        answer(read())


if __name__ == "__main__":
    sys.exit(main())

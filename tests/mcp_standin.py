"""A stand-in for an agent's program that plays both its session and its own `mcp` commands. No real CLI starts.

Usage: python mcp_standin.py <config.json> [the agent's arguments ...]

The config names the session stand-in (`chat_standin.py` or `rpc_standin.py`) and its own arguments, the log of the
`mcp` commands, and the replies. Arguments that start `mcp` are one of the agent's own MCP commands: the stand-in logs
its arguments, its input, its folder, its pid and the environment values `env_keys` names, then answers with the reply
of its verb (`add-json`, `add`, `remove`, `list`): `out` and `err` written, `code` the exit code, `hang` true never
ends, `child` true starts a grandchild that sleeps first and logs its pid. The config is read at each start, so a test
can change a reply between two commands. Any other arguments start the session stand-in with them. With `env_keys`
those values are logged at the session's start too (`k` "session").
"""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import time


def main() -> int:
    config_path, *args = sys.argv[1:]
    with open(config_path, encoding="utf-8") as f:
        config = json.load(f)
    env = {key: os.environ.get(key) for key in config.get("env_keys", [])}
    if args[:1] != ["mcp"]:
        if config.get("env_keys"):
            with open(config["mcp_log"], "a", encoding="utf-8") as log:
                log.write(json.dumps({"k": "session", "argv": args, "env": env}) + "\n")
        sys.argv = [config["standin"], *config["standin_args"], *args]
        runpy.run_path(config["standin"], run_name="__main__")
        return 0
    data = sys.stdin.buffer.read().decode("utf-8")
    verb = args[1] if len(args) > 1 else ""
    reply = config.get("replies", {}).get(verb, {})
    record = {"k": "mcp", "argv": args, "stdin": data, "cwd": os.getcwd(), "pid": os.getpid(), "env": env}
    if reply.get("child"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        record["child"] = child.pid
    with open(config["mcp_log"], "a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
    if reply.get("hang"):
        while True:
            time.sleep(1)
    sys.stdout.write(reply.get("out", ""))
    sys.stderr.write(reply.get("err", ""))
    sys.stdout.flush()
    sys.stderr.flush()
    return int(reply.get("code", 0))


if __name__ == "__main__":
    sys.exit(main())

"""Reads Claude's plan limits with no model turn: claude_meter.py prints one JSON line of the windows.

Starts Claude Code on its stream-json route with no settings and no MCP server, sends `initialize` and `get_usage`,
prints the `rate_limits` rows as Claude Code gives them (kind, percent, percent_precise, resets_at), and closes."""
import json, os, re, shutil, subprocess, sys, threading, time


def read(timeout=40):
    env = {k: v for k, v in os.environ.items() if not re.match(r"(?i)CLAUDECODE|CLAUDE_CODE_ENTRYPOINT|CLAUDE_CODE_SSE", k)}
    p = subprocess.Popen([shutil.which("claude"), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                          "--verbose", "--setting-sources", "", "--strict-mcp-config"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
    threading.Timer(timeout, p.kill).start()
    for n, req in enumerate(({"subtype": "initialize", "hooks": None}, {"subtype": "get_usage", "skip_behaviors": True})):
        p.stdin.write(json.dumps({"type": "control_request", "request_id": f"m{n}", "request": req}) + "\n")
        p.stdin.flush()
    out = None
    for line in p.stdout:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        resp = r.get("response") or {}
        if r.get("type") == "control_response" and resp.get("request_id") == "m1":
            out = resp.get("response") or resp
            break
    p.stdin.close()
    p.kill()
    return {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rate_limits": (out or {}).get("rate_limits"),
            "available": (out or {}).get("rate_limits_available"), "error": (out or {}).get("error") if out else "no reply"}


if __name__ == "__main__":
    print(json.dumps(read()), flush=True)
    os._exit(0)

"""The size of what each CLI sends before any work: startup.py prints one line a set-up and writes
abc-notes/efficiency/step1/startup.json. Each line is one one-word turn on the smallest model at low effort; the
size is the first call's context as the CLI reports it. A part's size is the difference between two set-ups."""
import json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

NOTES = Path(os.environ.get("ABC_NOTES", Path(__file__).resolve().parents[2] / "notes"))
ASK = "Reply with the one word OK."
CLAUDE = {
    "as its owner uses it": [],
    "  without skills and commands": ["--disable-slash-commands"],
    "  without MCP servers and connectors": ["--strict-mcp-config"],
    "  without either": ["--strict-mcp-config", "--disable-slash-commands"],
    "  safe mode (no customisation at all)": ["--safe-mode"],
    "as it ships (no settings, no MCP)": ["--setting-sources", "", "--strict-mcp-config"],
    "  as it ships, without skills and commands": ["--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands"],
    "  with six tools": ["--setting-sources", "", "--strict-mcp-config", "--tools", "Bash,Edit,Write,Read,Grep,Glob"],
    "  with six tools, no skills": ["--setting-sources", "", "--strict-mcp-config", "--tools", "Bash,Edit,Write,Read,Grep,Glob", "--disable-slash-commands"],
    "  with no tools": ["--setting-sources", "", "--strict-mcp-config", "--tools", ""],
}
CODEX = {"as its owner uses it": [], "  without their config and rules": ["--ignore-user-config", "--ignore-rules", "-c", 'windows.sandbox="elevated"']}


def env():
    return {k: v for k, v in os.environ.items() if not re.match(r"(?i)CLAUDECODE$|CLAUDE_CODE_(ENTRYPOINT|SSE_PORT|SESSION)|AGENT_BRIDGE_PARENT|CODEX_(THREAD|SANDBOX)", k)} | {
        "AGENT_BRIDGE_STATE_DIR": str(Path(tempfile.gettempdir()) / "abc-eff" / "bridge-state")}


def claude(flags, cwd):
    p = subprocess.run([shutil.which("claude"), "-p", "--output-format", "json", "--model", "haiku", "--effort", "low", *flags], input=ASK,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env(), cwd=cwd, timeout=300)
    r = json.loads(p.stdout.strip().splitlines()[-1])
    u = r["usage"]
    its = [i for i in u.get("iterations") or [] if i.get("type") == "message"] or [u]
    f = its[0]
    return sum(f.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")), r.get("num_turns")


def codex(flags, cwd):
    p = subprocess.run([shutil.which("codex"), "exec", "--json", "--skip-git-repo-check", "-m", "gpt-6-luna", "-c", "model_reasoning_effort=low", *flags, "-"],
                       input=ASK, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env(), cwd=cwd, timeout=300)
    for line in p.stdout.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("type") == "turn.completed":
            return r["usage"]["input_tokens"], 1
    raise SystemExit(p.stdout[-300:] + p.stderr[-300:])


def main():
    cwd = tempfile.mkdtemp(prefix="abc-startup-")
    out = {}
    for name, table, fn in (("claude", CLAUDE, claude), ("codex", CODEX, codex)):
        if sys.argv[1:] and name not in sys.argv[1:]:
            continue
        for label, flags in table.items():
            try:
                size, turns = fn(flags, cwd)
            except Exception as x:  # noqa: BLE001 - one set-up that cannot start must not lose the others
                size, turns = None, str(x)[:200]
            out[f"{name}: {label.strip()}"] = size
            print(f"{name:7s}{label:46s}{size}  (model calls: {turns})", flush=True)
    f = NOTES / "efficiency" / "step1" / "startup.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

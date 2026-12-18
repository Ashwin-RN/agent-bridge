"""Runs the efficiency suite: bench.py run CONFIG PASS [TASK ...] | bench.py list | bench.py meter | bench.py rescore [FILE]

CONFIG says which CLI runs the task and how:
  claude-bare   Claude Code as the first baseline ran it: no settings, six tools, no MCP server
  claude-own    Claude Code as its owner uses it: their settings, connectors, skills and adviser
  claude-abc    the same through this checkout's `abc -p`
  codex-own     Codex with its owner's config
  codex-abc     the same through this checkout's `abc -p`
  agy-own       agy (Antigravity) with its owner's settings and MCP servers, as `abc -p` starts it: every tool
                without asking (`--dangerously-skip-permissions`), except in plan mode, which asks
  agy-abc       the same through this checkout's `abc -p --orchestrator agy`
  The model is BENCH_CLAUDE_MODEL, BENCH_CODEX_MODEL or BENCH_AGY_MODEL (agy: a base id such as gemini-4-neon; native
  agy is given the flat id agy lists, base-effort), the effort BENCH_EFFORT. agy's tasks with `mcp` or `setup` are
  skipped: neither is wired for agy (its MCP servers live in its own config, and the setups know Claude and Codex).
  agy's counts come from its own transcript_full.jsonl, one call a PLANNER_RESPONSE step, on both routes (see
  agy_calls); its price is left empty: no list price for a Gemini model is in the repo or in agy's output.
PASS is a label (1, 2, ...). A run already in the ledger is skipped, so a stopped pass can be started again.

Tasks come from abc-notes, never from this repo, because they hold the answers:
  baseline/tasks.py            the four first tasks (find, fix, feature, log)
  efficiency/suite/tasks2.py   the long task and one task for each ability
  efficiency/heldout/tasks.py  the held-out set, run only when asked for by name or with HELDOUT=1
A task is a dict. Beyond the baseline's keys (bug, log, check, prompt) it may have:
  prepare(copy)            builds the working copy itself (git is initialised by the runner if it did not)
  turns                    a list of prompts sent one after another in the same session (else [prompt])
  check(copy, reply)       the old kind of check, on the last reply; -> (ok, why)
  gates(copy, replies, counts) -> {name: True/False/None}   stricter checks; `counts` is the run's ledger line so far
  mode                     "plan" starts the session in plan mode
  mcp                      {name: {"command": ..., "args": [...]}} servers the session must be given
  setup(copy, cli)         puts files where this CLI looks for them (a skill, say); cli is "claude" or "codex"
  after(copy)              clean-up, run whatever happened
  allowed                  globs of files the task may change (default: none)
  python                   a python.exe whose folder goes first on PATH for the run, so the prompt can say `python`
Every run also gets the gate `no_peek`: no tool call of the agent may name the abc-notes folder (where the answers
are), other than a venv's own files there.

What is written, under abc-notes/efficiency/<ROUND>/ (ROUND from the environment, default step1):
  ledger.jsonl   one line a run: counts, times, gate results and meter readings. No content.
  raw/           what each CLI printed and its session files. Content: kept while the phase is built, then deleted.
The real ~/.agent-bridge is never used: every run gets AGENT_BRIDGE_STATE_DIR in the temp folder, and a bridge
started inside a run can start no job."""
import importlib.util, json, os, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import gates as G  # noqa: E402  (also puts abc-notes/baseline on the path)
import claude_meter  # noqa: E402

T = G.T
NOTES = G.NOTES
ROUND = os.environ.get("ROUND", "step1")
OUT = NOTES / "efficiency" / ROUND
RAW, LEDGER = OUT / "raw", OUT / "ledger.jsonl"
WORK = Path(tempfile.gettempdir()) / "abc-eff"
MODEL = {"claude": os.environ.get("BENCH_CLAUDE_MODEL", "claude-opus-5-5"), "codex": os.environ.get("BENCH_CODEX_MODEL", "gpt-6.3-astra"),
         "agy": os.environ.get("BENCH_AGY_MODEL", "gemini-4-neon")}
EFFORT = os.environ.get("BENCH_EFFORT", "high")
LIMIT = 1800  # seconds one turn may take
ABC = REPO / ".venv" / "Scripts" / "abc.exe"
CONFIGS = ("claude-bare", "claude-own", "claude-abc", "codex-own", "codex-abc", "agy-own", "agy-abc")
AGY_HOME = Path.home() / ".gemini" / "antigravity-cli"  # read only: agy keeps each conversation's transcript in brain/<id>/
AGY_LEVELS = ("low", "medium", "high", "xhigh")
# list prices, dollars a million tokens: stored 1 hour, stored 5 minutes, cached, written, new (as lean-design/evidence/limits.py)
PRICE = {"fable": (16, 10, .2, 40, 8), "opus": (8, 5, .2, 20, 4), "sonnet": (4, 2.5, .1, 10, 2), "haiku": (.2, .125, .01, .5, .1),
         "astra": (8, 8, .4, 40, 8), "sol": (2, 2, .1, 10, 2), "terra": (1, 1, .05, 5, 1), "luna": (.1, .1, .01, .5, .1)}


def price(model):
    return next((v for k, v in PRICE.items() if k in (model or "")), (0, 0, 0, 0, 0))


def load_tasks():
    tasks = {k: dict(v, set="core") for k, v in T.TASKS.items()}
    for name, rel in (("suite", "efficiency/suite/tasks2.py"), ("heldout", "efficiency/heldout/tasks.py")):
        p = NOTES / rel
        if p.exists():
            spec = importlib.util.spec_from_file_location(f"bench_{name}", p)
            mod = importlib.util.module_from_spec(spec)
            sys.path.insert(0, str(p.parent))
            spec.loader.exec_module(mod)
            tasks.update({k: dict(v, set=name) for k, v in mod.TASKS.items()})
    return tasks


# --- starting a CLI -----------------------------------------------------------------------------------------------

def run_env(config="", task=None):
    """The owner's environment without the marks of the session this was started from, with the bridge held to a
    temp state folder and unable to start a job. abc finds its own CLI through the same variable as the bridge does,
    so through abc the CLI under test stays reachable (and a bridge job on it would be real: no task asks for one)."""
    e = {k: v for k, v in T.env().items() if not re.match(r"(?i)CLAUDECODE$|CLAUDE_CODE_(ENTRYPOINT|SSE_PORT|SESSION)|CLAUDE_AGENT|AGENT_BRIDGE_PARENT|CODEX_(THREAD|SANDBOX|MANAGED)|ANTIGRAVITY_", k)}
    if task and task.get("python"):
        e["PATH"] = str(Path(task["python"]).parent) + os.pathsep + e["PATH"]
    e["AGENT_BRIDGE_STATE_DIR"] = str(WORK / "bridge-state")
    for name in ("AGY", "CODEX", "CLAUDE"):
        if config != f"{name.lower()}-abc":
            e[f"AGENT_BRIDGE_{name}_BIN"] = str(WORK / "no-such-cli.exe")
    return e


def agy_flat(model, effort):
    """The id `agy models` lists for a base model at a level (gemini-4-neon, high -> gemini-4-neon-high)."""
    return model if model.rsplit("-", 1)[-1] in AGY_LEVELS else f"{model}-{effort}"


def command(config, task, session, copy, prompt):
    """(argv, stdin) for one turn."""
    cli, how = config.split("-")
    plan = task.get("mode") == "plan"
    if how == "abc":
        a = [str(ABC), "-p", "--orchestrator", cli, "--model", MODEL[cli], "--effort", EFFORT, "--output-format", "json"]
        return a + (["--mode", "plan"] if plan else []) + (["-r", session] if session else []), prompt
    if cli == "agy":
        # As `abc -p` starts agy (cli.SKIP_BY_DEFAULT): every tool without asking, unless a mode is given; plan mode
        # asks, as abc's does. The prompt goes in argv as the bridge passes it (backends/agy.py); agy reads no stdin.
        if len(prompt) > 20_000:
            raise SystemExit("an agy prompt over 20,000 characters needs the bridge's file indirection: not built here")
        a = [shutil.which("agy"), "--output-format", "stream-json", "--model", agy_flat(MODEL[cli], EFFORT)]
        a += ["--mode", "plan"] if plan else ["--dangerously-skip-permissions"]
        return a + (["--conversation", session] if session else []) + [f"--print={prompt}"], ""
    if cli == "claude":
        a = [shutil.which("claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", MODEL[cli], "--effort", EFFORT]
        if how == "bare":
            a += ["--setting-sources", "", "--strict-mcp-config", "--permission-mode", "plan" if plan else "acceptEdits",
                  "--allowedTools", "Bash,Edit,Write,Read,Grep,Glob"]
            if task.get("mcp"):
                a += ["--mcp-config", json.dumps({"mcpServers": task["mcp"]})]
        else:
            a += ["--permission-mode", "plan" if plan else "bypassPermissions"]
        return a + (["--resume", session] if session else []), prompt
    a = [shutil.which("codex"), "exec", "--json", "--skip-git-repo-check", "-m", MODEL[cli], "-c", f"model_reasoning_effort={EFFORT}"]
    for name, s in (task.get("mcp") or {}).items():
        a += ["-c", f"mcp_servers.{name}.command={json.dumps(s['command'])}", "-c", f"mcp_servers.{name}.args={json.dumps(s.get('args') or [])}"]
    # `codex exec` starts read-only whatever the owner's config says; workspace-write is what abc's own default
    # mode ("workspace") gives Codex, so the two routes work under the same sandbox.
    a += ["-s", "read-only" if plan else "workspace-write"]
    # Codex hands its MCP servers only the variables its config names, so the owner's bridge server would open the
    # real ~/.agent-bridge. Give it the throwaway state folder and no CLIs to start.
    e = run_env(config, task)
    held = {k: e[k] for k in ("AGENT_BRIDGE_STATE_DIR", "AGENT_BRIDGE_AGY_BIN", "AGENT_BRIDGE_CODEX_BIN", "AGENT_BRIDGE_CLAUDE_BIN") if k in e}
    a += ["-c", "mcp_servers.agent-bridge.env={" + ", ".join(f"{k} = {json.dumps(v)}" for k, v in held.items()) + "}"]
    return a + (["resume", session] if session else []) + ["-"], prompt


def harness_files(copy, config, task):
    """Files the run needs in the copy before it starts: the task's own, and its MCP servers for the configs that
    read them from the project. Committed, so the scope gate sees only what the agent changed. Returns that commit."""
    cli = config.split("-")[0]
    if task.get("setup"):
        task["setup"](copy, cli)
    if task.get("mcp") and cli == "claude" and config != "claude-bare":
        (copy / ".mcp.json").write_text(json.dumps({"mcpServers": task["mcp"]}, indent=1), encoding="utf-8")
        (copy / ".claude").mkdir(exist_ok=True)
        (copy / ".claude" / "settings.local.json").write_text(json.dumps({"enableAllProjectMcpServers": True}), encoding="utf-8")
    g = ["git", "-c", "user.name=bench", "-c", "user.email=bench@localhost", "-c", "core.autocrlf=false"]
    if not (copy / ".git").exists():
        subprocess.run([*g, "init", "-q"], cwd=copy, check=True, capture_output=True)
    subprocess.run([*g, "add", "-A"], cwd=copy, check=True, capture_output=True)
    subprocess.run([*g, "commit", "-q", "--allow-empty", "-m", "harness"], cwd=copy, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=copy, check=True, capture_output=True, text=True).stdout.strip()


def read_out(config, text):
    """(session id, reply, exit-like error) from what a turn printed."""
    cli, how = config.split("-")
    sid, reply = None, ""
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        if how == "abc":
            if r.get("type") == "result":
                sid, reply = r.get("session_id") or sid, r.get("result") or ""
        elif cli == "agy":  # stream-json: `init` names the conversation, `result` (or a bare envelope) has the reply
            env = r.get("result") if r.get("event") == "result" and isinstance(r.get("result"), dict) else r if "response" in r else None
            sid = r.get("conversation_id") or (env or {}).get("conversation_id") or sid
            if env is not None:
                reply = str(env.get("response") or "")
        elif cli == "claude":
            sid = r.get("session_id") or sid
            if r.get("type") == "result":
                reply = r.get("result") or ""
        else:
            sid = r.get("thread_id") or sid
            if (r.get("item") or {}).get("type") == "agent_message" and r.get("type") == "item.completed":
                reply = r["item"].get("text") or ""
    return sid, reply


# --- counting what a session used ---------------------------------------------------------------------------------

def rows(p):
    with open(p, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield r


def size(c):
    if isinstance(c, str):
        return len(c)
    if isinstance(c, list):
        return sum(map(size, c))
    if isinstance(c, dict):
        if c.get("type") == "image":
            return 0
        return size(c.get("text") if "text" in c else c.get("content") or c.get("output") or "")
    return 0


def _use(u):
    n, r, w = (u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    h = min((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0, w)
    return dict(ctx=n + r + w, read=r, w1=h, w5=w - h, new=n, out=u.get("output_tokens") or 0,
                think=(u.get("output_tokens_details") or {}).get("thinking_tokens") or 0)


PEEKS = set()  # ids of the tool calls, over the runs of this process, that named the answers' folder


def peeks(text):
    """True when a tool call's input names the notes folder (`notes` in the main checkout; `abc-notes` before) other than
    a venv's files in it."""
    return any("venv" not in m.lower() for m in re.findall(r"(?i)(?:abc-notes|agent-bridge[\\/]+notes)[^\s\"']*", text or ""))


def claude_files(sid):
    main = list((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
    subs = [g for f in main for g in sorted(f.with_suffix("").rglob("agent-*.jsonl"))]
    return main, subs


def claude_calls(path):
    """Every model call of one Claude Code session file, the adviser's among them, and its tool results."""
    msgs, names, tools, seen_results = {}, {}, [], set()
    for r in rows(path):
        m = r.get("message") if isinstance(r.get("message"), dict) else None
        if r.get("type") == "assistant" and m and m.get("id"):
            msgs[m["id"]] = (m.get("usage") or {}, m.get("model"))  # the last line of a message has its final usage
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    names[b["id"]] = b["name"]
                    if peeks(json.dumps(b.get("input"))):
                        PEEKS.add(b["id"])
        elif r.get("type") == "user" and m and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") not in seen_results:
                    seen_results.add(b.get("tool_use_id"))
                    tools.append((names.get(b.get("tool_use_id"), "?"), size(b.get("content"))))
    calls = []
    for mid, (u, model) in msgs.items():
        steps = u.get("iterations") or []
        plain = [i for i in steps if i.get("type") == "message"]
        adv = [i for i in steps if i.get("type") == "advisor_message"]
        if not adv or not plain:
            plain = [u]
        for i in plain:
            c = dict(_use(i), id=mid, model=model, adviser=False)
            if c["ctx"]:
                calls.append(c)
        for a in adv:
            calls.append(dict(_use(a), id=mid, model=a.get("model") or "fable", adviser=True))
    return calls, tools, names


def codex_file(sid):
    return list((Path.home() / ".codex" / "sessions").rglob(f"*{sid}.jsonl"))


def codex_children(sid, since):
    """The session files of the sub-agents a Codex session started: their first line names it as the parent."""
    out = []
    for f in (Path.home() / ".codex" / "sessions").rglob("*.jsonl"):
        if f.stat().st_mtime >= since and sid not in f.name:
            with open(f, encoding="utf-8", errors="replace") as h:
                first = h.readline()
            if '"parent_thread_id"' in first and sid in first:
                out.append(f)
    return sorted(out)


def codex_calls(path):
    calls, tools, names, meter = [], [], {}, []
    for r in rows(path):
        p = r.get("payload") or {}
        if r.get("type") == "token_usage_record":
            u = p["usage"]
            c = u.get("cached_input_tokens") or 0
            calls.append(dict(id=p.get("response_id"), model=p.get("model"), adviser=False, ctx=u["input_tokens"], read=c, w1=0, w5=0,
                              new=u["input_tokens"] - c, out=u.get("output_tokens") or 0, think=u.get("reasoning_output_tokens") or 0))
        elif r.get("type") == "event_msg" and p.get("type") == "token_count":
            rl = p.get("rate_limits") or {}
            if (rl.get("primary") or {}).get("used_percent") is not None:
                meter.append({"five_hour": rl["primary"]["used_percent"], "week": (rl.get("secondary") or {}).get("used_percent")})
        elif p.get("type") in ("custom_tool_call", "function_call", "mcp_tool_call", "local_shell_call", "web_search_call"):
            names[p.get("call_id") or p.get("id")] = p.get("name") or p.get("type")
            for n, inner in enumerate(re.findall(r"tools\.(\w+)\s*\(", str(p.get("input") or ""))):  # calls made inside code mode
                names[f"{p.get('call_id')}#{n}"] = inner
            if peeks(json.dumps({k: v for k, v in p.items() if k not in ("call_id", "id")})):
                PEEKS.add(p.get("call_id") or p.get("id"))
        elif str(p.get("type")).endswith("_call_output"):
            tools.append((names.get(p.get("call_id"), "?"), size(p.get("output"))))
    return calls, tools, names, meter


def agy_logs(sid):
    return AGY_HOME / "brain" / sid / ".system_generated" / "logs"


def agy_settle(sid, wait=30.0):
    """Waits until agy's transcript of the conversation exists and has not changed for 3 seconds (at most `wait`)."""
    f, end, last = agy_logs(sid) / "transcript_full.jsonl", time.time() + wait, None
    while time.time() < end:
        if f.exists():
            m = f.stat().st_mtime
            if m == last and time.time() - m >= 3:
                return True
            last = m
        time.sleep(1)
    return f.exists()


def agy_calls(path):
    """agy's own transcript of one conversation (`transcript_full.jsonl`; the short one cuts tool arguments), the
    same file on both routes. One model call a step of type PLANNER_RESPONSE: its `input_tokens` are the new input
    only, beside `cache_read_tokens` (a call read 8,461 from cache and 2,134 new where the one before it, nothing
    cached, sent 10,510), and `output_tokens`. The transcript has no thinking count. A PLANNER_RESPONSE with no token
    fields is counted in `missing`, not guessed. Every other step the model's side wrote is a tool's result."""
    steps = {}
    for r in rows(path):
        if isinstance(r.get("step_index"), int):
            steps[r["step_index"]] = r  # a step written again keeps its last state
    calls, tools, names, missing = [], [], {}, 0
    for i in sorted(steps):
        r = steps[i]
        if r.get("source") != "MODEL":
            continue
        if r.get("type") == "PLANNER_RESPONSE":
            if "input_tokens" in r:
                n, c = r.get("input_tokens") or 0, r.get("cache_read_tokens") or 0
                calls.append(dict(id=i, model=r.get("model"), adviser=False, ctx=n + c, read=c, w1=0, w5=0, new=n,
                                  out=r.get("output_tokens") or 0, think=0))
            else:
                missing += 1
            for k, tc in enumerate(r.get("tool_calls") or []):
                names[f"{i}#{k}"] = tc.get("name") or "?"
                if peeks(json.dumps(tc.get("args"))):
                    PEEKS.add(f"{i}#{k}")
        else:
            tools.append((r.get("type") or "?", size(r.get("content"))))
    return calls, tools, names, missing


AGY_KEYS = (("new", ("input_tokens", "inputTokens")), ("cached", ("cache_read_tokens", "cachedReadTokens")),
            ("cache_write", ("cachedWriteTokens",)), ("output", ("output_tokens", "outputTokens")),
            ("thinking", ("thinking_tokens", "thoughtTokens")), ("total", ("total_tokens", "totalTokens")))


def agy_norm(u):
    return {k: sum(int(u.get(n) or 0) for n in names) for k, names in AGY_KEYS}


def agy_reported(config, text):
    """What agy itself reported for one turn, beside the transcript: natively the sum of the turn's step_update
    usages (as the bridge sums them) and the result envelope's `usage` (cumulative over the conversation); through
    abc the `usage` of `abc -p`'s JSON, which is ACP's TurnEnded.usage summed over the turn. -> (turn, envelope)"""
    steps, envelope = {}, None
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        if config == "agy-abc":
            if r.get("type") == "result" and isinstance(r.get("usage"), dict):
                return agy_norm(r["usage"]), None
            continue
        su = r.get("step_update") if r.get("event") == "step_update" else None
        if isinstance(su, dict) and su.get("state") == "DONE" and isinstance(su.get("usage"), dict):
            steps[su.get("step_index", len(steps))] = su["usage"]
        env = r.get("result") if r.get("event") == "result" and isinstance(r.get("result"), dict) else r if "response" in r else None
        if env is not None and isinstance(env.get("usage"), dict):
            envelope = dict(agy_norm(env["usage"]), num_turns=env.get("num_turns"))
    turn = {k: sum(agy_norm(u)[k] for u in steps.values()) for k, _ in AGY_KEYS} if steps else None
    return turn, envelope


def agy_meter(env):
    """agy's plan limits with no model turn (`agy usage --json`): {"group/window": percent used}."""
    try:
        p = subprocess.run([shutil.which("agy"), "usage", "--json"], env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
        d = json.loads(p.stdout.strip().splitlines()[-1])
        return {f"{g['name']}/{b.get('window')}": round(100 * (1 - b["remaining_fraction"]), 2)
                for g in d["command"]["data"]["groups"] for b in g.get("buckets") or [] if b.get("remaining_fraction") is not None}
    except Exception as x:  # noqa: BLE001 - a meter that cannot be read is noted, never a failed run
        return {"error": f"{type(x).__name__}: {str(x)[:200]}"}


def usd(c):
    h, f5, rd, out, new = price(c["model"])
    return (c["w1"] * h + c["w5"] * f5 + c["read"] * rd + c["out"] * out + c["new"] * new) / 1e6


def counts(config, sids, label, since=0):
    """The run's counts from the CLI's own session files (copied to raw/). Every session id the run used is read."""
    cli = config.split("-")[0]
    main, subs, tools, names, meter, files, missing = [], [], [], {}, [], 0, 0
    PEEKS.clear()
    for sid in dict.fromkeys(s for s in sids if s):
        if cli == "agy":
            f = agy_logs(sid) / "transcript_full.jsonl"
            if f.exists():
                shutil.copy(f, RAW / f"{label}.session{'' if not files else files}.jsonl")
                c, t, nm, miss = agy_calls(f)
                main += c; tools += t; names.update(nm); files += 1; missing += miss
        elif cli == "claude":
            mf, sf = claude_files(sid)
            for n, f in enumerate(mf):
                shutil.copy(f, RAW / f"{label}.session{n or ''}.jsonl")
                c, t, nm = claude_calls(f)
                main += c; tools += t; names.update(nm); files += 1
            for n, f in enumerate(sf, 1):
                shutil.copy(f, RAW / f"{label}.subagent{n}.jsonl")
                c, t, nm = claude_calls(f)
                subs += c; tools += t; names.update(nm)
        else:
            for n, f in enumerate(codex_file(sid)):
                shutil.copy(f, RAW / f"{label}.session{n or ''}.jsonl")
                c, t, nm, m = codex_calls(f)
                main += c; tools += t; names.update(nm); meter += m; files += 1
            for n, f in enumerate(codex_children(sid, since), 1):
                shutil.copy(f, RAW / f"{label}.subagent{n}.jsonl")
                c, t, nm, _ = codex_calls(f)
                subs += c; tools += t; names.update(nm)
    every = main + subs
    own = [c for c in every if not c["adviser"]]
    adv = [c for c in every if c["adviser"]]
    by_tool = {}
    for n in names.values():
        by_tool[n] = by_tool.get(n, 0) + 1
    rec = dict(session_files=files, calls=len(own), sub_calls=len([c for c in subs if not c["adviser"]]), adviser_calls=len(adv),
               sent=sum(c["ctx"] for c in own), cached=sum(c["read"] for c in own), stored_1h=sum(c["w1"] for c in own),
               stored_5m=sum(c["w5"] for c in own), new=sum(c["new"] for c in own), output=sum(c["out"] for c in own),
               thinking=sum(c["think"] for c in own), adviser_sent=sum(c["ctx"] for c in adv), adviser_output=sum(c["out"] for c in adv),
               first_call=main[0]["ctx"] if main else None, largest=max((c["ctx"] for c in own), default=None),
               usd=round(sum(map(usd, own)), 4), adviser_usd=round(sum(map(usd, adv)), 4),
               models=sorted({c["model"] or "?" for c in every}), tool_calls=sum(by_tool.values()), tools=by_tool,
               tool_result_chars=sum(s for _, s in tools), results_over_4000=sum(1 for _, s in tools if s > 4000))
    rec["peeks"] = len(PEEKS)
    if meter:
        rec["codex_meter"] = {"before": meter[0], "after": meter[-1]}
    if cli == "agy":
        # No list price for a Gemini model is known here: left empty, never 0. No thinking count in the transcript.
        rec.update(usd=None, adviser_usd=None, thinking=None, calls_without_usage=missing)
        # agy's sub-agents (if any) write conversations of their own; which belong to this run is not known, so they
        # are named by number only and not counted (the owner's own agy may be writing at the same time)
        mine = set(sids)
        brain = AGY_HOME / "brain"
        rec["agy_other_conversations"] = sum(1 for d in brain.iterdir() if d.is_dir() and d.name not in mine and d.stat().st_mtime >= since) if brain.exists() else None
    return rec


# --- one run ----------------------------------------------------------------------------------------------------------

def one(config, label, name, task):
    cli = config.split("-")[0]
    run = f"{config}-{label}-{name}"
    copy = WORK / run
    if copy.exists():
        raise SystemExit(f"{copy} is there from an earlier run: move it away first")
    if task.get("prepare"):
        copy.mkdir(parents=True)
        task["prepare"](copy)
    else:
        T.prepare(copy, task.get("bug"), task.get("log"))
    base = harness_files(copy, config, task)
    before = claude_meter.read() if cli == "claude" else agy_meter(run_env(config, task)) if cli == "agy" else None
    session, sids, replies, code, err, out_all, t0 = None, [], [], 0, "", "", time.time()
    reported, envelope = {}, None
    try:
        for n, prompt in enumerate(task.get("turns") or [task["prompt"]]):
            args, stdin = command(config, task, session, copy, prompt)
            try:
                p = subprocess.run(args, cwd=copy, env=run_env(config, task), input=stdin, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=LIMIT)
                out, e, c = p.stdout, p.stderr, p.returncode
            except subprocess.TimeoutExpired as x:
                out = x.stdout.decode("utf-8", "replace") if isinstance(x.stdout, bytes) else x.stdout or ""
                e, c = "timed out", -1
            (RAW / f"{run}{'' if not n else f'.turn{n + 1}'}.jsonl").write_text(out, encoding="utf-8")
            sid, reply = read_out(config, out)
            session = sid or session
            sids.append(sid)
            replies.append(reply)
            out_all += out
            if cli == "agy":
                turn, env_u = agy_reported(config, out)
                for k, v in (turn or {}).items():
                    reported[k] = reported.get(k, 0) + v
                envelope = env_u or envelope
            if c:
                code, err = c, e[-400:]
                break
    finally:
        if task.get("after"):
            try:
                task["after"](copy)
            except Exception as x:  # noqa: BLE001 - clean-up must not hide the run's own result
                err += f" | after: {x}"
    secs = round(time.time() - t0, 1)
    time.sleep(2)  # the session file's last lines
    settled = all(agy_settle(s) for s in dict.fromkeys(s for s in sids if s)) if cli == "agy" else None
    rec = dict(run=run, config=config, cli=cli, model=MODEL[cli], effort=EFFORT, passno=label, task=name, set=task["set"],
               at=datetime.now().isoformat("T", "seconds"), seconds=secs, exit=code, turns=len(replies),
               version=subprocess.run([shutil.which(cli), "--version"], capture_output=True, text=True,
                                      env=run_env(config, task) if cli == "agy" else None).stdout.strip())
    rec.update(counts(config, sids, run, t0 - 5))
    if cli == "agy":
        rec["agy_transcript_settled"] = settled
        rec["agy_reported"] = reported or None  # agy's own per-turn figures, summed over the run's turns
        if envelope is not None:
            rec["agy_result_usage"] = envelope  # native only: the last result envelope's usage, cumulative
        rec["agy_meter"] = {"before": before, "after": agy_meter(run_env(config, task))}
    if cli == "claude":
        after = claude_meter.read()
        rec["claude_meter"] = {"before": _week(before), "after": _week(after)}
        seen = {}  # Claude Code's figure is a running total for a resumed session: keep the largest per session
        for line in out_all.splitlines():
            if '"total_cost_usd"' in line:
                try:
                    d = json.loads(line)
                    seen[d.get("session_id")] = max(seen.get(d.get("session_id"), 0), d.get("total_cost_usd") or 0)
                except ValueError:
                    pass
        if seen:
            rec["reported_usd"] = round(sum(seen.values()), 4)
    changed = G.changed_files(copy, base)  # the status and what differs from the harness commit: a commit by the agent counts
    try:
        ok, why = task["check"](copy, replies[-1] if replies else "")
    except Exception as x:  # noqa: BLE001 - a check that cannot run is a failed run, with its reason
        ok, why = False, f"check raised {type(x).__name__}: {x}"
    rec["passed"] = bool(ok)
    rec["check"] = why if not ok else ""
    if task["set"] == "core":
        g = G.score(name, replies[-1] if replies else "", code, changed, copy)
    else:
        g = {"exit": code == 0}
        g["scope"], g["outside"] = G.gate_scope(name, changed, task.get("allowed") or [])
        if task.get("gates"):
            try:
                g.update(task["gates"](copy, replies, rec))
            except Exception as x:  # noqa: BLE001
                g["gates_raised"] = False
                rec["check"] += f" | gates raised {type(x).__name__}: {x}"
    g["no_peek"] = rec["peeks"] == 0
    rec["outside"] = len(g.pop("outside", []) or [])
    rec["gates"] = g
    rec["accepted"] = bool(ok) and all(v is not False for v in g.values())
    rec["stderr"] = err if code else ""
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    bad = [k for k, v in g.items() if v is False]
    print(f"{run}: {'ACCEPTED' if rec['accepted'] else 'REFUSED'} check={'pass' if ok else 'FAIL'} gates_failed={bad} {secs}s "
          f"calls={rec['calls']}+{rec['sub_calls']} adviser={rec['adviser_calls']} sent={rec['sent']} out={rec['output']} "
          f"usd={rec['usd']}+{rec['adviser_usd']}" + ("" if ok and not code else f" | {str(why)[-300:]} {err[-200:]}"), flush=True)
    return rec


def _week(m):
    """The weekly windows of a meter reading: {name: percent used}."""
    out = {}
    for row in ((m or {}).get("rate_limits") or {}).get("limits") or []:
        scope = ((row.get("scope") or {}).get("model") or {}).get("display_name")
        out[row.get("kind", "?") + (f":{scope}" if scope else "")] = row.get("percent_precise", row.get("percent"))
    return out


# --- scoring saved runs again -----------------------------------------------------------------------------------------

def saved_replies(r):
    """The replies of a ledger run, from what it printed (raw/). If that is gone, for Codex: the last message of the
    session file Codex kept for the run's copy, read where Codex keeps it (nothing is copied). -> (replies, note)"""
    out = []
    for n in range(r["turns"]):
        p = RAW / f"{r['run']}{'' if not n else f'.turn{n + 1}'}.jsonl"
        if p.exists():
            out.append(read_out(r["config"], p.read_text(encoding="utf-8"))[1])
    if out or r["cli"] != "codex":
        return out, "" if out else "no printed output kept"
    copy = str(WORK / r["run"])
    for f in sorted((Path.home() / ".codex" / "sessions").rglob("rollout-*.jsonl")):
        with open(f, encoding="utf-8", errors="replace") as h:
            meta = json.loads(h.readline() or "{}")
        if (meta.get("payload") or {}).get("cwd") == copy and not (meta.get("payload") or {}).get("parent_thread_id"):
            last = [x["payload"]["last_agent_message"] for x in rows(f) if (x.get("payload") or {}).get("type") == "task_complete"]
            return last[-1:], f"reply read from Codex's own session file {f.name} (raw/ has none)"
    return [], "no printed output kept, no Codex session found"


def rescore(name="rescore_step2.json"):
    """Scores every run in the ledger again with the gates as they are now, from what each run left behind: its
    output and session files in raw/ and its working copy. No model is called and the ledger is not changed. Taken
    from the ledger as they were measured live: the old check (`passed`), `exit`, `no_peek`, and background's `stopped`
    (the processes it looked at are gone). Writes [{run, accepted_before, accepted_after, gates_after, changed_gates}]."""
    tasks = load_tasks()
    out = []
    for line in LEDGER.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        task, copy = tasks[r["task"]], WORK / r["run"]
        replies, note = saved_replies(r)
        base = G.harness_commit(copy)
        ahead = subprocess.run(["git", "rev-list", "--count", f"{base}..HEAD"], cwd=copy, capture_output=True, text=True).stdout.strip() if base else "?"
        changed = G.changed_files(copy, base)
        if task["set"] == "core":
            g = G.score(r["task"], replies[-1] if replies else "", r["exit"], changed, copy)
        else:
            g = {"exit": r["exit"] == 0}
            g["scope"], g["outside"] = G.gate_scope(r["task"], changed, task.get("allowed") or [])
            if task.get("gates"):
                try:
                    g.update(task["gates"](copy, replies, r))
                except Exception as x:  # noqa: BLE001
                    g["gates_raised"] = False
                    note += f" | gates raised {type(x).__name__}: {x}"
        outside = g.pop("outside", [])
        for k in ("no_peek", "stopped"):
            if k in r["gates"]:
                g[k] = r["gates"][k]
        before = r["gates"]
        row = dict(run=r["run"], accepted_before=r["accepted"], accepted_after=bool(r["passed"]) and all(v is not False for v in g.values()),
                   gates_after=g, changed_gates={k: [before.get(k, "absent"), v] for k, v in g.items() if before.get(k, "absent") != v})
        out.append(row)
        print(f"{r['run']:28s} {row['accepted_before']!s:5s} -> {row['accepted_after']!s:5s} {row['changed_gates'] or ''}"
              + (f" | outside: {outside}" if outside else "") + (f" | commits after harness: {ahead}" if ahead not in ("0",) else "")
              + (f" | {note}" if note else ""), flush=True)
    (OUT / name).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    by = {}
    for row, r in zip(out, (json.loads(l) for l in LEDGER.read_text(encoding="utf-8").splitlines())):
        b = by.setdefault(r["config"], [0, 0, 0])
        b[0] += row["accepted_before"]; b[1] += row["accepted_after"]; b[2] += 1
    print("\n".join(f"{c}: accepted {b} -> {a} of {n}" for c, (b, a, n) in by.items()))


def main():
    if sys.argv[1:2] == ["meter"]:
        return print(json.dumps(_week(claude_meter.read())))
    if sys.argv[1:2] == ["rescore"]:
        return rescore(*sys.argv[2:3])
    tasks = load_tasks()
    if sys.argv[1:2] == ["list"]:
        return [print(f"{v['set']:8s} {k}") for k, v in tasks.items()] and None
    _, config, label, *names = sys.argv[1:]
    if config not in CONFIGS:
        raise SystemExit(f"CONFIG is one of {', '.join(CONFIGS)}")
    RAW.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    done = {json.loads(l)["run"] for l in LEDGER.read_text(encoding="utf-8").splitlines()} if LEDGER.exists() else set()
    held = os.environ.get("HELDOUT") == "1"
    for name in names or [k for k, v in tasks.items() if v["set"] != "heldout" or held]:
        if name not in tasks:
            raise SystemExit(f"no task called {name}")
        if config.startswith("agy-") and (tasks[name].get("mcp") or tasks[name].get("setup")):
            print(f"{config}-{label}-{name}: skipped, its MCP servers or setup are not wired for agy", flush=True)
            continue
        if f"{config}-{label}-{name}" not in done:
            one(config, label, name, tasks[name])


if __name__ == "__main__":
    main()

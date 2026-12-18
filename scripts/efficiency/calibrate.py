"""How Claude's weekly meter counts each kind of token: calibrate.py LOAD [SIZE] appends one line to
abc-notes/efficiency/step1/calibration.jsonl.

A load is made almost wholly of one kind of token, with the meter read before it and three times after it (at once,
after one minute, after three), so the meter's own delay shows too:

  read   one session: a long made-up text is sent once, then SIZE short turns each read it back from the cache
  store  SIZE fresh sessions, each sending a different long made-up text once (nothing can be read from a cache)
  write  SIZE turns that each ask for a long answer on a short conversation
  idle   no load at all: what the meter does by itself in the same time (other use of the account shows here)

Claude Code runs as the first baseline ran it (no settings, no MCP server), with no tools, at low effort so that
thinking adds little. The counts are the CLI's own. Nothing else may use the Claude account while a load runs:
this script cannot tell its own use from anyone else's.

calibrate.py fit   solves the lines so far for points of the week per million tokens of each kind."""
import json, os, random, re, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import claude_meter  # noqa: E402

NOTES = Path(os.environ.get("ABC_NOTES", Path(__file__).resolve().parents[2] / "notes"))
OUT = NOTES / "efficiency" / "step1" / "calibration.jsonl"
MODEL = os.environ.get("BENCH_CLAUDE_MODEL", "claude-opus-5-5")
WORDS = int(os.environ.get("CAL_WORDS", "90000"))  # words of made-up text in a long prompt (about 1.5 tokens each)
KINDS = ("read", "stored_1h", "stored_5m", "new", "output")


def text(seed):
    r = random.Random(seed)
    return " ".join("".join(r.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(r.randint(3, 9))) for _ in range(WORDS))


def week(m):
    return {row.get("kind", "?") + (":" + s if (s := ((row.get("scope") or {}).get("model") or {}).get("display_name")) else ""):
            row.get("percent_precise", row.get("percent")) for row in ((m or {}).get("rate_limits") or {}).get("limits") or []}


def turn(prompt, session=None):
    env = {k: v for k, v in os.environ.items() if not re.match(r"(?i)CLAUDECODE$|CLAUDE_CODE_(ENTRYPOINT|SSE_PORT|SESSION)", k)}
    a = [shutil.which("claude"), "-p", "--output-format", "json", "--model", MODEL, "--effort", "low", "--setting-sources", "",
         "--strict-mcp-config", "--tools", ""] + (["--resume", session] if session else [])
    p = subprocess.run(a, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                       cwd=os.environ.get("TEMP"), timeout=1200)
    try:
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise SystemExit(f"a turn gave no result: exit {p.returncode} {p.stderr[-300:]} {p.stdout[-300:]}")
    if r.get("is_error"):
        print("error turn:", str(r.get("result"))[:300], r.get("api_error_status"), r.get("terminal_reason"), flush=True)
    u = r.get("usage") or {}
    cc = u.get("cache_creation") or {}
    w = u.get("cache_creation_input_tokens") or 0
    h = min(cc.get("ephemeral_1h_input_tokens") or 0, w)
    return r.get("session_id"), dict(read=u.get("cache_read_input_tokens") or 0, stored_1h=h, stored_5m=w - h,
                                     new=u.get("input_tokens") or 0, output=u.get("output_tokens") or 0,
                                     usd=r.get("total_cost_usd") or 0, error=bool(r.get("is_error")))


def load(kind, size):
    total = dict.fromkeys((*KINDS, "usd"), 0)
    turns = 0

    def add(u):
        nonlocal turns
        turns += 1
        for k in total:
            total[k] += u[k]
        if u["error"]:
            raise SystemExit("a turn ended in an error: stopping the load")

    stamp = int(time.time())
    if kind == "read":
        sid, u = turn("Here is a text. Reply with the one word READY.\n\n" + text(stamp))
        add(u)
        for n in range(size):
            sid2, u = turn(f"Reply with the one word OK{n}.", sid)
            add(u)
    elif kind == "store":
        for n in range(size):
            add(turn("Here is a text. Reply with the one word READY.\n\n" + text(stamp + n))[1])
    elif kind == "write":
        for n in range(size):
            add(turn(f"Write a detailed, original essay of about 6000 words on the history of topic number {stamp + n} "
                     "in an invented world. Plain prose, no headings, no lists. Do not stop early.")[1])
    elif kind == "idle":
        time.sleep(size * 20)
    return total, turns


def main():
    if sys.argv[1:] == ["fit"]:
        return fit()
    kind, size = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 4
    before = week(claude_meter.read())
    t0 = time.time()
    total, turns = load(kind, size)
    secs = round(time.time() - t0)
    after = [week(claude_meter.read())]
    for wait in (60, 120):
        time.sleep(wait)
        after.append(week(claude_meter.read()))
    rec = dict(at=time.strftime("%Y-%m-%dT%H:%M:%S"), load=kind, size=size, model=MODEL, turns=turns, seconds=secs, before=before,
               after_0=after[0], after_60=after[1], after_180=after[2], **total)
    # list price from the token kinds (Opus): Claude Code's own figure is a running total on a resumed session
    rec["usd"] = round((rec["read"] * .2 + rec["stored_1h"] * 8 + rec["stored_5m"] * 5 + rec["new"] * 4 + rec["output"] * 20) / 1e6, 4)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec), flush=True)


def fit():
    """Least squares over the loads: points of the week per million tokens, for the kinds that the loads vary."""
    recs = [json.loads(l) for l in OUT.read_text(encoding="utf-8").splitlines()]
    recs = [r for r in recs if r["load"] != "idle" and r["model"] == MODEL]
    stored = "stored_1h" if sum(r["stored_1h"] for r in recs) >= sum(r["stored_5m"] for r in recs) else "stored_5m"
    cols = ("read", stored, "output")
    rows_ = [[(r[c] + (r["new"] if c == stored else 0)) / 1e6 for c in cols] for r in recs]
    y = [r["after_180"]["weekly_all"] - r["before"]["weekly_all"] for r in recs]
    n = len(cols)
    A = [[sum(a[i] * a[j] for a in rows_) for j in range(n)] for i in range(n)]
    b = [sum(a[i] * v for a, v in zip(rows_, y)) for i in range(n)]
    for i in range(n):  # Gauss-Jordan
        p = max(range(i, n), key=lambda k: abs(A[k][i]))
        A[i], A[p], b[i], b[p] = A[p], A[i], b[p], b[i]
        if abs(A[i][i]) < 1e-12:
            return print("not enough different loads to tell the kinds apart yet")
        for k in range(n):
            if k != i:
                f = A[k][i] / A[i][i]
                A[k] = [x - f * z for x, z in zip(A[k], A[i])]
                b[k] -= f * b[i]
    w = {c: b[i] / A[i][i] for i, c in enumerate(cols)}
    print("points of the week per million tokens:", {c: round(v, 3) for c, v in w.items()})
    if w["read"] > 0:
        print("against a cached token:", {c: round(v / w["read"], 1) for c, v in w.items()})
    for r, a, v in zip(recs, rows_, y):
        print(f"  {r['load']:6s} moved {v:+.1f}, the fit says {sum(w[c] * x for c, x in zip(cols, a)):+.2f}; list price ${r['usd']}")


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)

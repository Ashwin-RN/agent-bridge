"""Compare a round against the baseline, task by task.

    compare.py ROUND CONFIG [BASE_CONFIG]     e.g. compare.py step2 claude-abc claude-own

Tokens are the fuller count: everything sent and written, the adviser's included. Dollars are list price, the
adviser's included: the stand-in for limit use. Passes of one task are averaged.
"""
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

NOTES = Path(os.environ.get("ABC_NOTES", Path.home() / "abc-notes")) / "efficiency"


def rows(rnd, config):
    out = defaultdict(list)
    for line in open(NOTES / rnd / "ledger.jsonl", encoding="utf-8"):
        r = json.loads(line)
        if r["config"] == config and r["model"] not in ("haiku", "gpt-6-luna") and "fable" not in r["model"]:
            out[r["task"]].append(r)
    return out


def tokens(r):
    return r["sent"] + r["output"] + (r.get("adviser_sent") or 0) + (r.get("adviser_output") or 0)


def mean(rs, f):
    return sum(f(r) for r in rs) / len(rs)


def main():
    rnd, config = sys.argv[1], sys.argv[2]
    base_config = sys.argv[3] if len(sys.argv) > 3 else config.replace("-abc", "-own")
    base, new = rows("step1", base_config), rows(rnd, config)
    tt = [0, 0, 0, 0, 0, 0]
    print(f"{'task':11s} {'acc':>5s} {'tokens before':>14s} {'after':>11s} {'less':>6s} {'$ before':>9s} {'after':>7s} {'less':>6s} {'$ no adv':>9s} {'after':>7s} {'calls':>9s} {'secs':>9s}")
    for task in new:
        if task not in base:
            continue
        b, n = base[task], new[task]
        tb, tn = mean(b, tokens), mean(n, tokens)
        ub, un = mean(b, lambda r: r["usd"] + r["adviser_usd"]), mean(n, lambda r: r["usd"] + r["adviser_usd"])
        mb, mn = mean(b, lambda r: r["usd"]), mean(n, lambda r: r["usd"])
        for i, v in enumerate((tb, tn, ub, un, mb, mn)):
            tt[i] += v
        print(f"{task:11s} {sum(r['accepted'] for r in n)}/{len(n)}   {tb:14,.0f} {tn:11,.0f} {100 * (1 - tn / tb):5.0f}% {ub:9.3f} {un:7.3f} {100 * (1 - un / ub):5.0f}% {mb:9.3f} {mn:7.3f} "
              f"{mean(b, lambda r: r['calls']):4.1f}>{mean(n, lambda r: r['calls']):4.1f} {mean(b, lambda r: r['seconds']):4.0f}>{mean(n, lambda r: r['seconds']):4.0f}")
    print(f"{'all':11s}       {tt[0]:14,.0f} {tt[1]:11,.0f} {100 * (1 - tt[1] / tt[0]):5.0f}% {tt[2]:9.3f} {tt[3]:7.3f} {100 * (1 - tt[3] / tt[2]):5.0f}% {tt[4]:9.3f} {tt[5]:7.3f} ({100 * (1 - tt[5] / tt[4]):.0f}% less without the adviser)")


if __name__ == "__main__":
    main()

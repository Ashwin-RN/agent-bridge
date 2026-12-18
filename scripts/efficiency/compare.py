"""Compare a round against the baseline, task by task.

    compare.py ROUND CONFIG [BASE_CONFIG]     e.g. compare.py step2 claude-abc claude-own

The baseline is read from the round step1, or from BASE_ROUND when that is set (agy's baseline is a round of its own,
e.g. BASE_ROUND=agy-smoke compare.py agy-smoke agy-abc).

Tokens are the fuller count: everything sent and written, the adviser's included. Dollars are list price, the
adviser's included: the stand-in for limit use. A set-up with no list price (agy) shows a dash for dollars. Passes of
one task are averaged.
"""
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

NOTES = Path(os.environ.get("ABC_NOTES", Path(__file__).resolve().parents[2] / "notes")) / "efficiency"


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


def dollars(rs, f):
    """The mean of a price, or None when any run has no price."""
    return None if any(r.get("usd") is None for r in rs) else mean(rs, f)


def money(v, width):
    return f"{'-':>{width}s}" if v is None else f"{v:{width}.3f}"


def less(before, after):
    return f"{'-':>6s}" if not before or after is None else f"{100 * (1 - after / before):5.0f}%"


def main():
    rnd, config = sys.argv[1], sys.argv[2]
    base_config = sys.argv[3] if len(sys.argv) > 3 else config.replace("-abc", "-own")
    base_round = os.environ.get("BASE_ROUND", "step1")
    base, new = rows(base_round, base_config), rows(rnd, config)
    if not set(base) & set(new):
        raise SystemExit(f"no task of {config} in {rnd} has a {base_config} run in {base_round} (BASE_ROUND names another round)")
    tt = [0, 0, 0, 0, 0, 0]
    print(f"{'task':11s} {'acc':>5s} {'tokens before':>14s} {'after':>11s} {'less':>6s} {'$ before':>9s} {'after':>7s} {'less':>6s} {'$ no adv':>9s} {'after':>7s} {'calls':>9s} {'secs':>9s}")
    for task in new:
        if task not in base:
            continue
        b, n = base[task], new[task]
        tb, tn = mean(b, tokens), mean(n, tokens)
        ub, un = dollars(b, lambda r: r["usd"] + r["adviser_usd"]), dollars(n, lambda r: r["usd"] + r["adviser_usd"])
        mb, mn = dollars(b, lambda r: r["usd"]), dollars(n, lambda r: r["usd"])
        for i, v in enumerate((tb, tn, ub, un, mb, mn)):
            tt[i] = None if v is None or tt[i] is None else tt[i] + v
        print(f"{task:11s} {sum(r['accepted'] for r in n)}/{len(n)}   {tb:14,.0f} {tn:11,.0f} {less(tb, tn)} {money(ub, 9)} {money(un, 7)} {less(ub, un)} {money(mb, 9)} {money(mn, 7)} "
              f"{mean(b, lambda r: r['calls']):4.1f}>{mean(n, lambda r: r['calls']):4.1f} {mean(b, lambda r: r['seconds']):4.0f}>{mean(n, lambda r: r['seconds']):4.0f}")
    adv = "" if tt[4] is None or tt[5] is None or not tt[4] else f" ({100 * (1 - tt[5] / tt[4]):.0f}% less without the adviser)"
    print(f"{'all':11s}       {tt[0]:14,.0f} {tt[1]:11,.0f} {less(tt[0], tt[1])} {money(tt[2], 9)} {money(tt[3], 7)} {less(tt[2], tt[3])} {money(tt[4], 9)} {money(tt[5], 7)}{adv}")


if __name__ == "__main__":
    main()

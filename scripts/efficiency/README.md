# The Efficiency phase's measuring harness

Runs the same tasks on an agent's own CLI and through `abc -p`, counts every call, scores each run, and writes one
row a run (counts only, no content). It spends real quota: read `bench.py`'s header before a round.

| File | What it does |
|---|---|
| `bench.py` | `run CONFIG PASS [TASK...]`, `list`, `meter`. Configs: `claude-own`, `claude-abc`, `claude-bare`, `codex-own`, `codex-abc`, `agy-own`, `agy-abc` |
| `gates.py`, `mutants/` | The checks a run must pass to be accepted; `gates.py selftest`, `gates.py rescore` |
| `compare.py` | `compare.py ROUND CONFIG [BASE_CONFIG]`: a round against the baseline (round step1, or `BASE_ROUND`), task by task |
| `claude_meter.py` | Claude's plan limits, read with no model turn |
| `calibrate.py` | Loads of one kind of token with the limit read around each; `calibrate.py fit` |
| `startup.py` | The size of the first call in each set-up |

The tasks, their hidden answers and every result are not in Git. They live in a notes folder (`notes` in the main checkout by default, which Git ignores,
`ABC_NOTES` to name another): `baseline/tasks.py` (core tasks), `efficiency/suite/` (ability tasks),
`efficiency/heldout/` (held-out tasks), `efficiency/<round>/ledger.jsonl` (results). Where a script's notes still say
`abc-notes`, the folder's old name, they mean this one. Without that folder the harness
does not run. The hidden answers stay out of the repo so that an agent under test cannot read them.

Each run works in a fresh copy under the temp folder and gives any bridge it starts a throwaway state folder.

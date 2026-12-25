"""A folder's stages (`abc run`) from start to end with real agents, in a made-up folder and a temp state folder.

Run from the checkout:  uv run python scripts/live-checks/stages.py [claude|codex|agy ...]
A command makes a list of made-up tickets, an agent sorts it, and an agent writes a report that a second one checks. For each
agent: a whole run, in which the report is spoiled once behind its writer's back; a run that is killed while the sorting agent is
at work; and one that goes on from there. Exit code 1 if anything did not go as it should.
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from _bridge import bridge_env, temp_dir

from agent_bridge.chat.stages import hosts
from agent_bridge.chat.stages.runner import AGAIN, FINISHED, GO, NOBODY, wished

MODELS = {"claude": "claude:haiku", "codex": "codex:astra", "agy": "agy:neon"}  # with their route: a new state folder holds no lists of models
SPOILED = "There are 3 open tickets. All together they have been open for 7 days. T-100 has waited longest.\n"
PY = f'"{Path(sys.executable).as_posix()}"'
COLLECT = """import csv, random
rows = [(f"T-{100 + n}", random.randint(1, 90), random.choice(["open", "open", "closed"])) for n in range(14)]
with open("tickets.csv", "w", newline="", encoding="utf-8") as out:
    csv.writer(out).writerows([("ticket", "days_open", "state"), *rows])
print(len(rows), "tickets")
"""
CHECK = """import csv, sys
rows = list(csv.DictReader(open("../collect/tickets.csv", encoding="utf-8")))
want = sorted((int(r["days_open"]) for r in rows if r["state"] == "open"), reverse=True)
have = [int(r["days_open"]) for r in csv.DictReader(open("sorted.csv", encoding="utf-8"))]
if have != want: sys.exit(f"days_open should read {want} from top to bottom, and reads {have}")
"""


def make(folder: Path, model: str) -> None:
    for name in ("collect", "sort", "report"):
        (folder / name).mkdir()
    texts = {
        "abc.md": f"# Tickets\n1. collect/: run `{PY} collect.py`\n2. sort/: edit, small, model {model}\n3. report/: writing, small, model {model}, check, stop for me\n",
        "collect/collect.py": COLLECT, "collect/STAGE.md": "## What goes out\n`tickets.csv`\n", "sort/check.py": CHECK,
        "sort/STAGE.md": "Keep the tickets that are open, the longest open first, with the same three columns.\n\n## What comes in\n`../collect/tickets.csv`\n\n"
                         f"## What goes out\n`sorted.csv`\n\n## Done when\nrun `{PY} check.py`\n",
        "report/STAGE.md": "Write at most 60 words: how many tickets are open, how many days they have been open all together (the sum), and which one has "
                           "waited longest. Figures in digits.\n\n## What comes in\n`../sort/sorted.csv`\n\n## What goes out\n`report.md`\n",
    }
    for name, text in texts.items():
        (folder / name).write_text(text, encoding="utf-8")


class Host(hosts.InTerminal):
    """Says yes to each question of the run itself, and no to each of an agent's, which should ask none."""

    def __init__(self, folder: Path, state: Path, spoil: bool = False) -> None:
        super().__init__(str(folder), state, read=input)
        self.report, self.spoil, self.asked, self.agents_asked, self.rows = folder / "report/report.md", spoil, [], [], []

    def row(self, event) -> None:
        super().row(event)
        if event.state in ("finished", "failed", "stopped"):
            self.rows.append(event.name)
            if self.spoil and event.name == "3 report" and self.report.exists():
                self.spoil = False
                self.report.write_text(SPOILED, encoding="utf-8")

    async def ask(self, question):
        mine = question.request_id.startswith(hosts.ROW)
        (self.asked if mine else self.agents_asked).append(question.heading or question.title)
        self.tell(f"\n[{'the run' if mine else 'AN AGENT'} asks] {question.heading or question.title}\n{question.detail or ''}")
        ids = [option.id for option in question.options]
        return (GO if GO in ids else next(one for one in ids if one != AGAIN) if mine else "", "")


async def check(agent: str) -> int:
    state, failed = temp_dir("abc-live-state-"), 0
    folder = Path(tempfile.gettempdir()) / state.name.replace("state", "stages")
    folder.mkdir()  # not by `mkdtemp`, which shuts out every other Windows user, and Codex's sandbox is one
    os.environ.update({key: value for key, value in bridge_env(state).items() if key == "AGENT_BRIDGE_STATE_DIR"})
    make(folder, MODELS[agent])

    def said(what: str, ok: bool, more: object = "") -> None:
        nonlocal failed
        failed += not ok
        print("PASS" if ok else "FAIL", agent, what, more if not ok else "", flush=True)

    def right() -> bool:
        with open(folder / "sort/sorted.csv", encoding="utf-8") as opened:
            days = [int(row["days_open"]) for row in csv.DictReader(opened)]
        text = (folder / "report/report.md").read_text(encoding="utf-8")
        return str(len(days)) in text and f"{sum(days):,}".replace(",", "") in text.replace(",", "")

    began, host = time.monotonic(), Host(folder, state, spoil=True)
    code = await host.go(wished([]))
    said("runs from start to end", code == FINISHED and right(), code)
    said("the second agent caught the spoiled report, and it was put right", host.rows.count("3 report, second look") >= 2, host.rows)
    said("asked before the commands and after each stage", len(host.asked) == 4, host.asked)
    questions = list(host.agents_asked)

    going = subprocess.Popen([sys.executable, "-m", "agent_bridge.chat.cli", "run", str(folder)], env=bridge_env(state), stdin=subprocess.DEVNULL)
    held, end = {}, time.monotonic() + 120
    while held.get("sort", {}).get("state") != "running" and going.poll() is None and time.monotonic() < end:
        await asyncio.sleep(0.2)
        try:
            held = json.loads((folder / ".abc-run/state.json").read_text(encoding="utf-8")).get("stages", {})
        except (OSError, ValueError):
            continue
    await asyncio.sleep(3)
    said("a later run needs no answer up to the agent", going.poll() is None and held.get("sort", {}).get("state") == "running", held)
    going.kill()
    going.wait()
    tickets = (folder / "collect/tickets.csv").read_bytes()
    again = subprocess.run([sys.executable, "-m", "agent_bridge.chat.cli", "run", str(folder)], env=bridge_env(state), stdin=subprocess.DEVNULL)
    said("with nobody there, a stage that was cut off is not run again", again.returncode == NOBODY, again.returncode)
    host = Host(folder, state)
    code = await host.go(wished([]))
    said("goes on from there to the end", code == FINISHED and right() and "1 collect" not in host.rows and (folder / "collect/tickets.csv").read_bytes() == tickets, host.rows)
    said("stops only where the map says so", [one.split(" ")[0] for one in host.asked] == ["2", "3"], host.asked)
    said("no agent asked anything", not (questions := questions + host.agents_asked), questions)
    print(f"{agent}: {time.monotonic() - began:.0f} s; {folder}; {state}")
    return failed


if __name__ == "__main__":
    chosen = sys.argv[1:] or list(MODELS)
    if unknown := [name for name in chosen if name not in MODELS]:
        sys.exit(f"unknown agent {unknown}; choose from {list(MODELS)}")
    sys.exit(1 if sum(asyncio.run(check(name)) for name in chosen) else 0)

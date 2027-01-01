"""Checks a change: `uv run python scripts/check.py`, or `--full` for every test.

The quick check reads the whole code with the linters, and runs the changed test files and the fast tests of what
changed. It takes a minute or two and ends with exit code 0 only if all of it passed. It can miss a fault, so before
main the full suite decides. One check runs at a time on a PC, whichever worktree it is for: a second one waits."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from checks import pick, suite

ROOT = Path(__file__).resolve().parents[1]
FAST = 0.3  # seconds; a slower test waits for the full suite unless its own file changed
SHOWN = 10  # failures shown one by one


def say(text: str = "") -> None:
    print(text, flush=True)


def state(root: Path) -> str:
    """A mark of the exact files checked. A check holds for them alone."""
    told = pick.git(root, "status", "--porcelain=v1", "--untracked-files=all", "--no-renames", "-z")
    mark = hashlib.sha256(told.encode())
    for name in (entry[3:] for entry in told.split("\0") if entry):
        path = root / name
        mark.update(path.read_bytes() if path.is_file() else b"gone")
    return pick.git(root, "rev-parse", "--short", "HEAD").strip() + (f"+{mark.hexdigest()[:8]}" if told else "")


@contextlib.contextmanager
def only_one(path: Path) -> Iterator[None]:
    """Hold the lock for this PC; the system lets go of it if this process dies."""
    with path.open("a+b") as held:
        told = False
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    held.seek(0)
                    msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not told:
                    say("waiting: another check is running on this PC")
                told = True
                time.sleep(1)
        yield


def lint(rust: bool) -> list[str]:
    """Run the linters; each that finds something gives its own words."""
    here = Path(sys.executable).parent
    window = ["--manifest-path", str(ROOT / "window" / "Cargo.toml"), "--locked"]
    todo = [("code (ruff)", [str(here / "ruff"), "check", "--no-cache", "--quiet", "--output-format", "concise", "."]),
            ("layers (import-linter)", [str(here / "lint-imports"), "--no-cache"])]
    if rust:
        # the size of an enum's parts is a hint about memory, not a fault
        todo += [("window (clippy)", ["cargo", "clippy", "--quiet", *window, "--", "-D", "warnings",
                                      "-A", "clippy::large_enum_variant"]),
                 ("window (tests)", ["cargo", "test", "--quiet", *window])]
    found = []
    for name, command in todo:
        began = time.monotonic()
        try:
            done = subprocess.run(command, cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace",
                                  env={**os.environ, "PYTHONUTF8": "1"})
            bad, words = done.returncode != 0, (done.stdout + done.stderr).strip()
        except FileNotFoundError:
            bad, words = True, f"{command[0]} is not installed here (`uv sync` brings the Python tools)"
        say(f"  {'FAILED' if bad else 'ok':<7}{name}, {time.monotonic() - began:.1f} s")
        if bad:
            found.append(f"{name}:\n{words[-3000:]}")
    return found


def load(path: Path) -> dict[str, float]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # times only order the work: without them it takes a little longer


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--full", action="store_true", help="every test, not only those of the change")
    ask.add_argument("--base", default="main", help="the branch the change goes to (main)")
    ask.add_argument("--lanes", type=int, default=min(6, os.cpu_count() or 1), help="parts that run side by side")
    ask.add_argument("--dry-run", action="store_true", help="say what would run, and run nothing")
    args = ask.parse_args()

    import agent_bridge

    if not Path(agent_bridge.__file__).resolve().is_relative_to(ROOT):
        say(f"FAILED: this Python tests {Path(agent_bridge.__file__).parent}, not this folder. "
            "Run it as `uv run python scripts/check.py` in this worktree.")
        return 1

    shared = Path(pick.git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    times = shared / "check-times.json"
    files = pick.changed(ROOT, args.base)
    chosen = pick.pick(ROOT, files)
    if not files and not args.full:
        say(f"Nothing differs from {args.base}.")
        return 0
    say(f"{len(files)} files differ from {args.base}; {len(chosen.files)} test files import or name them"
        + (", and the window changed" if chosen.rust else ""))
    for name in chosen.unseen[:SHOWN]:
        say(f"  no test imports or names {name}: only the full suite can reach it")
    if cut := pick.cut_tests(ROOT, args.base):
        say("  OWNER: tests that were there before lost lines. Each such edit needs the owner's yes: " + ", ".join(cut))

    out = Path(tempfile.mkdtemp(prefix="check-"))
    with only_one(shared / "check.lock"):
        began, before, seconds = time.monotonic(), state(ROOT), load(times)
        wrong = [] if args.dry_run else lint(chosen.rust or args.full)
        test_files = sorted(chosen_all(ROOT)) if args.full else chosen.files
        listed, listing = [], time.monotonic()
        try:
            listed = suite.list_tests(ROOT, out, test_files, args.lanes)
        except suite.CannotList as exc:
            wrong.append(f"pytest cannot list the tests, so none ran:\n{exc}")
        names = listed if args.full else [
            name for name in listed if name.split("::", 1)[0] in chosen.whole or seconds.get(name, 0.0) < FAST]
        say(f"  {len(names)} tests, listed in {time.monotonic() - listing:.0f} s" + (f"; {len(listed) - len(names)} slower ones wait for the full suite"
                                       if len(names) < len(listed) else ""))
        if args.dry_run:
            suite.remove(out)
            say("\n".join(wrong))
            return 1 if wrong else 0
        if names:
            result = suite.run(ROOT, out, out / "t", names, seconds, args.lanes, lambda text: say(f"  {text}"))
            faults = result.faults()
            wrong += faults[:SHOWN] + ([f"and {len(faults) - SHOWN} more"] if len(faults) > SHOWN else [])
            keep = {name: each for name, each in seconds.items() if not args.full or name in set(names)}
            keep |= {row["id"]: round(row["seconds"], 2) for row in result.rows if row["outcome"] == "passed"}
            fresh = times.with_suffix(f".{os.getpid()}")
            fresh.write_text(json.dumps(keep), encoding="utf-8")
            os.replace(fresh, times)
            for why in sorted({row["why"] for row in result.skipped}):
                say(f"  skipped {sum(row['why'] == why for row in result.skipped)}: {why}")
        if state(ROOT) != before:
            wrong.append("files changed while the check ran, so it says nothing about them: run it again")
        took = time.monotonic() - began

    if wrong:
        say(f"\nFAILED in {took:.0f} s, for {before}. Each part's output is in {out}")
        for each in wrong:
            say(f"- {each}")
        return 1
    suite.remove(out)
    say(f"\nPASSED{' (every test)' if args.full else ''} in {took:.0f} s, for {before}")
    if not args.full:
        say(f"Before main: the full suite, as {chosen.full}." if chosen.full else "Before main: nothing more, only documents changed.")
    return 0


def chosen_all(root: Path) -> set[str]:
    return pick.Tests(root).all()


if __name__ == "__main__":
    sys.exit(main())

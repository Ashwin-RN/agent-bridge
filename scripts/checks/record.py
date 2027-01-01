"""Runs pytest for one part of a check and writes down what each test did: `record.py SPEC.json`.

The spec names the files, the tests to keep (none: all), where the rows go and whether to list only. Each test is one
row, written when it has ended, so a process that dies leaves its unfinished tests out and `suite.py` misses them. The
spec comes as a file, not in the environment, so no program that a test starts sees any of it."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


class Recorder:
    def __init__(self, spec: dict) -> None:
        self.keep = set(spec["keep"]) if spec["keep"] is not None else None
        self.rows = Path(spec["rows"])
        self.list_only = spec["list_only"]
        self.now: dict[str, dict] = {}

    def write(self, row: dict) -> None:
        with self.rows.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def pytest_collection_modifyitems(self, items: list) -> None:
        if self.keep is not None:
            items[:] = [item for item in items if item.nodeid in self.keep]

    def pytest_collection_finish(self, session) -> None:
        if self.list_only:
            for item in session.items:
                self.write({"id": item.nodeid})

    def pytest_runtest_logreport(self, report) -> None:
        row = self.now.setdefault(report.nodeid, {"id": report.nodeid, "outcome": "passed", "seconds": 0.0, "why": ""})
        row["seconds"] += report.duration
        if report.failed and row["outcome"] != "failed":
            crash = getattr(report.longrepr, "reprcrash", None)
            row.update(outcome="failed", why=crash.message if crash else str(report.longrepr))
        elif report.skipped and row["outcome"] == "passed":
            why = report.longrepr[2] if isinstance(report.longrepr, tuple) else getattr(report, "wasxfail", "")
            row.update(outcome="skipped", why=why)

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.write(self.now.pop(nodeid))


def main() -> int:
    import pytest

    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    sys.path[0] = os.getcwd()  # as `python -m pytest` has it, not this folder
    return pytest.main([*spec["args"], *spec["files"]], plugins=[Recorder(spec)])


if __name__ == "__main__":
    sys.exit(main())

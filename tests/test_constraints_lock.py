"""constraints.txt, the tested versions the install scripts install with, matches uv.lock.

It must hold every package of the lock that agent-bridge with its chat extra needs (no dev group, not the project
itself), each at the lock's version, and nothing else. Markers in the file are left out of the comparison.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "agent-bridge"
EXTRA = "chat"


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _lock_closure() -> set[tuple[str, str]]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {_normal(p["name"]): p for p in lock["package"]}
    root = packages[_normal(PROJECT)]
    todo = list(root.get("dependencies", [])) + list(root.get("optional-dependencies", {}).get(EXTRA, []))
    seen: set[str] = set()
    found: set[tuple[str, str]] = set()
    while todo:
        dep = todo.pop()
        name = _normal(dep["name"])
        extras = tuple(dep.get("extra", ()))
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        package = packages[name]
        found.add((name, package["version"]))
        todo.extend(package.get("dependencies", []))
        for extra in extras:
            todo.extend(package.get("optional-dependencies", {}).get(extra, []))
    return found


def _constraints() -> list[tuple[str, str]]:
    found = []
    for line in (ROOT / "constraints.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        requirement = line.split(";", 1)[0].strip()
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s=]+)", requirement)
        assert match, f"not a name==version line: {line!r}"
        found.append((_normal(match.group(1)), match.group(2)))
    return found


def test_constraints_match_the_lock() -> None:
    listed = _constraints()
    assert len(listed) == len(set(listed)), "a package is listed twice"
    want = _lock_closure()
    assert _normal(PROJECT) not in {name for name, _ in listed}, "the project itself is listed"
    missing = sorted(want - set(listed))
    extra = sorted(set(listed) - want)
    assert not missing and not extra, (
        f"constraints.txt does not match uv.lock: missing {missing}, not in the lock {extra}. Regenerate it with "
        "the command in its header"
    )

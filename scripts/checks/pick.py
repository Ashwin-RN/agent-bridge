"""What a change can touch, worked out from the code itself: no map is kept by hand.

A test file belongs to a changed file if it, or a helper it uses, imports that module or names the file or module in its
text (a program started by name, a patch by string, a document, a recording). This is one step only, not everything a
change reaches: here nearly every test reaches nearly every module. So a pick is a quick answer and never the last one."""

from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath

PACKAGE = "agent_bridge"
SHARED = {"pyproject.toml", "uv.lock", ".python-version", "tests/conftest.py"}  # these can change any test's outcome


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, encoding="utf-8").stdout


def changed(root: Path, base: str) -> list[str]:
    """Every file that differs from where this branch left `base`: committed, not committed and new."""
    since = git(root, "merge-base", base, "HEAD").strip()
    named = git(root, "diff", "--name-only", "--no-renames", "-z", since) + git(
        root, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted({name for name in named.split("\0") if name})


def cut_tests(root: Path, base: str) -> list[str]:
    """Test files that were there before and lost lines: the owner is asked before such a change goes in."""
    since = git(root, "merge-base", base, "HEAD").strip()
    rows = git(root, "diff", "--numstat", "--no-renames", "--diff-filter=MD", since, "--", "tests").splitlines()
    return [name for added, gone, name in (row.split("\t", 2) for row in rows) if gone != "0"]


def module(path: str) -> str | None:
    """`src/agent_bridge/chat/cli.py` is `agent_bridge.chat.cli`."""
    parts = PurePosixPath(path)
    if parts.suffix != ".py" or parts.parts[:2] != ("src", PACKAGE):
        return None
    held = parts.with_suffix("").parts[1:]
    return ".".join(held[:-1] if held[-1] == "__init__" else held)


@dataclass
class Pick:
    whole: set[str] = field(default_factory=set)  # test files that changed themselves: all of their tests
    near: set[str] = field(default_factory=set)  # test files of what changed: their fast tests
    unseen: list[str] = field(default_factory=list)  # changed files that no test imports or names
    rust: bool = False
    full: str = ""  # why the full suite is needed before main; empty if it is not

    @property
    def files(self) -> list[str]:
        return sorted(self.whole | self.near)


class Tests:
    """The Python files of `tests/`: what each imports and says, its helpers' share included."""

    def __init__(self, root: Path) -> None:
        self.said = {path.stem: path.read_text(encoding="utf-8") for path in sorted((root / "tests").glob("*.py"))}
        self.found = {name: _imported(text) for name, text in self.said.items()}

    @cached_property
    def with_helpers(self) -> dict[str, set[str]]:
        """Each test file with the other files of `tests/` it uses, by import or by name (a stand-in it starts)."""
        named = {name: {other for other in self.said if other != name and (
            other in self.found[name] or f"{other}.py" in text)} for name, text in self.said.items()}
        held = {}
        for name in (each for each in self.said if each.startswith("test_")):
            todo, done = [name], set()
            while todo:
                one = todo.pop()
                if one not in done:
                    done.add(one)
                    todo += named[one]
            held[name] = done
        return held

    def using(self, test_file: str) -> set[str]:
        return {_path(name) for name, held in self.with_helpers.items() if test_file in held}

    def importing(self, name: str, package: bool = False) -> set[str]:
        # in the text, `agent_bridge.jobs.LIMIT` names the module jobs, but `agent_bridge.chat.cli` not the package chat
        told = re.compile(rf"(?<![\w.]){re.escape(name)}(?!{r'[.\w]*' if package else ''}\w)") if "." in name else None
        hit = {one for one, text in self.said.items() if name in self.found[one] or (told and told.search(text))}
        return {_path(name) for name, held in self.with_helpers.items() if held & hit}

    def naming(self, *words: str) -> set[str]:
        hit = {one for one, text in self.said.items() if any(word in text for word in words)}
        return {_path(name) for name, held in self.with_helpers.items() if held & hit}

    def all(self) -> set[str]:
        return {_path(name) for name in self.with_helpers}


def _path(name: str) -> str:
    return f"tests/{name}.py"


def _imported(text: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            found |= {each.name for each in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module} if node.module != PACKAGE else set()
            found |= {f"{node.module}.{each.name}" for each in node.names}
    return found


def pick(root: Path, files: list[str]) -> Pick:
    made, tests = Pick(), Tests(root)
    for file in files:
        path = PurePosixPath(file)
        if path.parts[0] == "window":
            made.rust = True
        if file in SHARED or path.parts[:2] == ("scripts", "checks"):
            made.near |= tests.all()
            continue
        if path.parts[0] == "tests" and path.suffix == ".py":
            if path.name.startswith("test_") and (root / file).exists():
                made.whole.add(file)
            hit = tests.using(path.stem)
        elif name := module(file):
            hit = tests.importing(name, package=path.name == "__init__.py")
        elif path.parts[0] == "window":  # the packaged program is held against its source
            hit = tests.naming(path.name, "build_window")
        else:
            hit = tests.naming(path.name) or (tests.naming(f"{path.parent.name}/", f'"{path.parent.name}"')
                                              if "fixtures" in path.parts else set())
        made.near |= hit
        if not hit and file not in made.whole and path.suffix != ".md":
            made.unseen.append(file)
    made.near -= made.whole
    code = [file for file in files if not file.endswith(".md") or file.startswith(("src/", "skills/"))]
    if code:
        made.full = f"{len(code)} of the changed files are more than documents"
    return made

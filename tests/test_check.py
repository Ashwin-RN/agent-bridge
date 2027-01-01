"""The check command (`scripts/check.py`) passes only if every test ran once and passed.

Each test here makes a small project of its own and breaks it in one way."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from checks import pick, suite  # noqa: E402

GOOD = "def test_one():\n    pass\n\n\ndef test_two(tmp_path):\n    (tmp_path / 'kept').touch(0o444)\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _run(tmp_path: Path, files: dict[str, str], each: float | None = None) -> suite.Result:
    """`each`: the seconds every test is said to take; with many, each gets a part of its own."""
    root, out = _write(tmp_path / "project", files), tmp_path / "out"
    out.mkdir()
    names = suite.list_tests(root, out, sorted(files), 2)
    return suite.run(root, out, out / "t", names, dict.fromkeys(names, each) if each else {}, 2)


def test_every_test_ran_once_and_passed(tmp_path: Path) -> None:
    result = _run(tmp_path, {"tests/test_a.py": GOOD, "tests/test_budgets.py": GOOD})
    assert result.faults() == []
    assert sorted(row["id"] for row in result.rows) == sorted(result.listed)
    assert len(result.rows) == 4
    assert not list((tmp_path / "out" / "t").iterdir())  # nothing of it is left, a read-only file neither


@pytest.mark.parametrize(("body", "said"), [
    ("def test_bad():\n    assert 1 == 2\n", "assert 1 == 2"),
    ("import pytest\n\n\n@pytest.fixture\ndef it():\n    yield\n    raise OSError('left open')\n\n\ndef test_bad(it):\n    pass\n",
     "left open"),
    # the process is gone in the middle of a test, and says that all is well
    ("import os\n\n\ndef test_bad():\n    os._exit(0)\n", "test_bad: never finished"),
    # every test passed, and then the process itself went wrong
    ("import atexit\nimport os\n\n\ndef test_bad():\n    atexit.register(os._exit, 3)\n", "ended with 3"),
], ids=["fails", "fails while cleaning up", "ends the process", "ends badly"])
def test_one_bad_test_fails_the_run(tmp_path: Path, body: str, said: str) -> None:
    faults = _run(tmp_path, {"tests/test_a.py": GOOD, "tests/test_b.py": body}).faults()
    assert any(said in fault for fault in faults), faults


def test_a_file_that_cannot_be_read_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(suite.CannotList, match="no_such_module"):
        _run(tmp_path, {"tests/test_a.py": GOOD, "tests/test_b.py": "import no_such_module\n"})


@pytest.mark.parametrize(("change", "said"), [
    (lambda parts: parts[1:], "never finished"),
    (lambda parts: [*parts, parts[0]], "ran more often"),
], ids=["lost", "twice"])
def test_a_part_that_is_lost_or_runs_twice_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change, said: str,
) -> None:
    made = suite.parts
    monkeypatch.setattr(suite, "parts", lambda names, *rest: change(made(names, *rest)) if names else [])
    faults = _run(tmp_path, {"tests/test_a.py": GOOD}).faults()
    assert faults and all(said in fault for fault in faults), faults


def test_a_part_that_hangs_is_stopped_and_a_long_one_that_goes_on_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(suite, "SILENT_LIMIT", 8)
    long = "import time\nimport pytest\n\n\n@pytest.mark.parametrize('n', range(4))\ndef test_on(n):\n    time.sleep(3)\n"
    hangs = "import time\n\n\ndef test_hangs():\n    time.sleep(600)\n"
    result = _run(tmp_path, {"tests/test_a.py": long, "tests/test_b.py": hangs}, each=1.5)
    assert sum(row["outcome"] == "passed" for row in result.rows) == 4
    assert any("no test ended for 8 s" in fault for fault in result.faults())
    assert any("test_hangs: never finished" in fault for fault in result.faults())


def test_nothing_runs_beside_a_test_with_a_time_limit(tmp_path: Path) -> None:
    busy = "import time\nfrom pathlib import Path\n\n\ndef test_busy():\n" \
           "    Path('busy-NAME').touch()\n    time.sleep(3)\n    Path('busy-NAME').unlink()\n"
    timed = "import time\nfrom pathlib import Path\n\n\ndef test_it():\n    began = time.monotonic()\n" \
            "    for _ in range(20):\n        assert not list(Path().glob('busy-*'))\n        time.sleep(0.1)\n" \
            "    took = time.monotonic() - began\n    assert took < 60\n"
    others = {f"tests/test_{name}.py": busy.replace("NAME", name) for name in "bcd"}
    result = _run(tmp_path, {"tests/test_a.py": timed, **others}, each=60)
    assert result.faults() == [] and len(result.rows) == 4


def test_parts_hold_every_test_once_however_long_they_take() -> None:
    names = [f"tests/test_{file}.py::test_{n}" for file in range(9) for n in range(30)]
    seconds = {name: (i % 17) ** 2 / 10 for i, name in enumerate(names)}
    for lanes in (1, 3, 8):
        made = suite.parts(names, seconds, lanes)
        assert sorted(name for part in made for name in part) == sorted(names)
        assert len(made) > lanes


PROJECT = {
    "src/agent_bridge/__init__.py": "",
    "src/agent_bridge/jobs.py": "LIMIT = 3\n",
    "src/agent_bridge/quiet.py": "",
    "scripts/tool.ps1": "",
    "docs/a.md": "",
    "tests/helper.py": "from agent_bridge.jobs import LIMIT\n",
    "tests/test_direct.py": "from agent_bridge import jobs\n",
    "tests/test_by_helper.py": "from helper import LIMIT\n",
    "tests/test_by_text.py": "WHAT = 'agent_bridge.jobs.LIMIT'\n",
    "tests/test_script.py": "RUN = 'scripts/tool.ps1'\n",
    "tests/test_other.py": "import agent_bridge\n",
}


def test_a_change_picks_the_tests_that_import_or_name_it(tmp_path: Path) -> None:
    root = _write(tmp_path, PROJECT)
    assert pick.pick(root, ["src/agent_bridge/jobs.py"]).files == [
        "tests/test_by_helper.py", "tests/test_by_text.py", "tests/test_direct.py"]
    assert pick.pick(root, ["scripts/tool.ps1"]).files == ["tests/test_script.py"]
    assert pick.pick(root, ["tests/helper.py"]).files == ["tests/test_by_helper.py"]
    assert pick.pick(root, ["tests/test_other.py"]).whole == {"tests/test_other.py"}
    assert len(pick.pick(root, ["uv.lock"]).files) == 5


def test_a_change_no_test_knows_is_said_and_only_documents_need_no_full_suite(tmp_path: Path) -> None:
    root = _write(tmp_path, PROJECT)
    quiet = pick.pick(root, ["src/agent_bridge/quiet.py"])
    assert quiet.unseen == ["src/agent_bridge/quiet.py"] and quiet.full
    documents = pick.pick(root, ["docs/a.md"])
    assert not documents.unseen and not documents.full
    assert pick.pick(root, ["window/src/app.rs"]).rust


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A Git project with the check command in it, and how to run that."""
    root = _write(tmp_path / "project", {
        "pyproject.toml": '[tool.ruff.lint]\nselect = ["F"]\n\n[tool.importlinter]\nroot_package = "agent_bridge"\n\n'
                          '[[tool.importlinter.contracts]]\nname = "jobs stays low"\ntype = "forbidden"\n'
                          'source_modules = ["agent_bridge.jobs"]\nforbidden_modules = ["agent_bridge.quiet"]\n',
        "src/agent_bridge/__init__.py": "", "src/agent_bridge/jobs.py": "LIMIT = 3\n", "src/agent_bridge/quiet.py": "",
        "tests/test_jobs.py": "from agent_bridge.jobs import LIMIT\n\n\ndef test_limit():\n    assert LIMIT > 2\n"})
    shutil.copytree(SCRIPTS / "checks", root / "scripts" / "checks", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(SCRIPTS / "check.py", root / "scripts" / "check.py")
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(root / "src"))
    (tmp_path / "temp").mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(tmp_path / "temp"))

    def git(*words: str) -> None:
        subprocess.run(["git", "-C", str(root), "-c", "user.name=a", "-c", "user.email=a@example.invalid", *words],
                       check=True, capture_output=True)

    git("init", "-b", "main")
    git("add", "-A")
    git("commit", "-m", "first")

    def check(*words: str) -> tuple[int, str]:
        done = subprocess.run([sys.executable, str(root / "scripts" / "check.py"), *words], cwd=root,
                              capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
        return done.returncode, done.stdout + done.stderr

    return root, check


def test_the_command_passes_a_good_change_and_fails_a_bad_one(project) -> None:
    root, check = project
    jobs = root / "src" / "agent_bridge" / "jobs.py"
    jobs.write_text("LIMIT = 4\n", encoding="utf-8")
    code, said = check()
    assert code == 0 and "PASSED" in said and "the full suite" in said, said
    assert not list((root.parent / "temp").iterdir())

    jobs.write_text("LIMIT = 1\n", encoding="utf-8")
    code, said = check()
    assert code == 1 and "test_limit" in said and "PASSED" not in said, said


def test_the_command_fails_on_what_the_linters_find(project) -> None:
    root, check = project
    (root / "src" / "agent_bridge" / "jobs.py").write_text(
        "from agent_bridge import quiet\n\nLIMIT = 4\nprint(quiet, no_such_name)\n", encoding="utf-8")
    code, said = check()
    assert code == 1 and "no_such_name" in said and "jobs stays low" in said, said


def test_a_check_says_nothing_about_files_that_changed_under_it(project) -> None:
    root, check = project
    (root / "tests" / "test_jobs.py").write_text(
        "from pathlib import Path\n\n\ndef test_writes():\n    Path('late.txt').write_text('new')\n", encoding="utf-8")
    code, said = check()
    assert code == 1 and "files changed while the check ran" in said, said
    assert "OWNER" in said and "tests/test_jobs.py" in said  # lines of a test that was there are gone


def test_a_check_of_another_checkout_is_refused(project, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, check = project
    _write(tmp_path / "other", {"agent_bridge/__init__.py": ""})
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "other"))
    code, said = check("--full")
    assert code == 1 and "not this folder" in said, said

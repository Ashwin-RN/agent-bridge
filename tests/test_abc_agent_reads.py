"""What `abc agent read` says a job had before it of the files it was given (`chat/agents/reads.py`): the outputs of
its tools, in the forms that the agents' shells and reading tools give them, against the files themselves."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from agent_bridge.chat.agents import scope as scoping
from agent_bridge.chat.agents.reads import ReadRecord
from agent_bridge.stream_events import StreamEvent

LICENCE = ["# Licensed to everyone under the same terms.", "# See the file LICENCE.", "", "import os", ""]


def text_of(name: str, functions: int) -> str:
    lines = list(LICENCE)
    for n in range(functions):
        lines += [f"def {name}_{n}(x):", "    if x is None:", "        return None", f"    return x + {n}", ""]
    return "\n".join(lines) + "\n"


def given(tmp_path: Path, **functions: int) -> scoping.Scope:
    for name, count in functions.items():
        (tmp_path / f"{name}.py").write_text(text_of(name, count), encoding="utf-8")
    return scoping.count([f"{name}.py" for name in functions], str(tmp_path))


def said(tmp_path: Path, scope: scoping.Scope, *outputs: str) -> str:
    record = ReadRecord(scope, str(tmp_path))
    for n, output in enumerate(outputs):
        record.note(StreamEvent("command_result", output=output, item_id=f"k{n}", exit_code=0))
    record.catch_up()
    return record.summary()


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell only")
@pytest.mark.parametrize("command", [
    "Get-Content a.py,b.py,c.py",
    "$files = Get-ChildItem *.py; foreach ($f in $files) { \"== $($f.Name) ==\"; $n = 1; "
    "Get-Content $f | ForEach-Object { '{0}: {1}' -f $n++, $_ } }",
])
def test_files_read_by_any_command_are_found_by_what_it_printed(tmp_path: Path, command: str) -> None:
    scope = given(tmp_path, a=20, b=20, c=20)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", command], cwd=tmp_path, capture_output=True,
                         text=True, check=True).stdout
    assert said(tmp_path, scope, out) == ("given 3 files, 315 lines; all of it came up in what its tools showed it.")


@pytest.mark.parametrize("form", ["{n}: {line}", "{n:>6}\t{line}", "{n:>6}→{line}", "a.py:{n}:{line}", "v2-x/a.py-{n}-{line}",
                                  r"C:\work\a.py:{n}: {line}", "{line}\r"])
def test_the_numbers_and_names_that_tools_write_before_a_line_do_not_count(tmp_path: Path, form: str) -> None:
    scope = given(tmp_path, a=4, b=4)
    shown = "\n".join(form.format(n=n, line=line) for n, line in enumerate(text_of("a", 4).splitlines(), 1))
    assert said(tmp_path, scope, shown).endswith(" Not at all: b.py.")
    assert "In part" not in said(tmp_path, scope, shown)


def test_a_part_shown_is_counted_as_that_part_and_once(tmp_path: Path) -> None:
    scope = given(tmp_path, a=10, b=10)
    lines = text_of("a", 10).splitlines()
    text = said(tmp_path, scope, "\n".join(lines[5:15]), "\n".join(lines[10:19]))
    assert text == ("given 2 files, 110 lines; 14 lines came up in what its tools showed it. "
                    "In part: a.py (14 of 55 lines). Not at all: b.py.")


def test_lines_that_files_share_say_nothing_of_a_file(tmp_path: Path) -> None:
    scope = given(tmp_path, a=3, b=3)
    text = said(tmp_path, scope, "\n".join(LICENCE), "    if x is None:\n        return None")
    assert text.startswith("given 2 files, 40 lines; 0 lines came up") and text.endswith("Not at all: a.py, b.py.")


def test_a_line_found_by_a_search_is_counted_alone(tmp_path: Path) -> None:
    scope = given(tmp_path, a=3, b=3)
    assert "In part: a.py (1 of 20 lines)" in said(tmp_path, scope, "a.py:11:def a_1(x):\n")


def test_a_short_line_counts_only_with_the_lines_around_it(tmp_path: Path) -> None:
    (tmp_path / "n.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    scope = scoping.count(["n.txt"], str(tmp_path))
    assert "Not at all: n.txt" in said(tmp_path, scope, "two\ntests passed")
    assert "n.txt (3 of 4 lines)" in said(tmp_path, scope, "one\ntwo\nthree")


def test_a_copy_of_another_file_is_counted_when_all_of_it_is_shown(tmp_path: Path) -> None:
    for name in ("one.py", "two.py"):
        (tmp_path / name).write_text(text_of("a", 3), encoding="utf-8")
    scope = scoping.count(["one.py", "two.py"], str(tmp_path))
    assert "all of it came up" in said(tmp_path, scope, text_of("a", 3))
    assert "Cannot be told, having no plain line that is only theirs: one.py, two.py." in said(tmp_path, scope, "\n".join(text_of("a", 3).splitlines()[:12]))


def test_only_the_part_given_is_asked_for(tmp_path: Path) -> None:
    given(tmp_path, a=10)
    scope = scoping.count(["a.py:6-10"], str(tmp_path))
    assert "all of it came up" in said(tmp_path, scope, "\n".join(text_of("a", 10).splitlines()[5:10]))


def test_a_big_load_is_compared_quickly(tmp_path: Path) -> None:
    import time
    scope = given(tmp_path, **{f"f{n}": 600 for n in range(5)})  # 15,000 lines, most of them shared
    start = time.perf_counter()
    text = said(tmp_path, scope, *(text_of(f"f{n}", 600) for n in range(5)), *(text_of("f0", 600) for _ in range(20)))
    assert "all of it came up" in text and time.perf_counter() - start < 5


def test_only_an_edit_that_was_made_is_a_change(tmp_path: Path) -> None:
    record = ReadRecord(scoping.Scope(), str(tmp_path))
    at = {name: str(tmp_path / name) for name in ("claude.py", "refused.py", "agy.py", "failed.py", "codex.py")}
    for event in (
        StreamEvent("file_edit", tool="Write", path=at["claude.py"], item_id="e1", status="ok"),
        StreamEvent("tool_call", tool="Edit", path=at["refused.py"], item_id="e2"),
        StreamEvent("tool_result", tool="Edit", item_id="e2", status="error", output="Permission denied."),
        StreamEvent("tool_call", tool="write_to_file", path=at["agy.py"], item_id="e3"),  # agy: made, with no diff
        StreamEvent("tool_result", tool="write_to_file", item_id="e3", status="completed"),
        StreamEvent("tool_call", tool="replace_file_content", path=at["failed.py"], item_id="e4"),
        StreamEvent("tool_result", tool="replace_file_content", item_id="e4", status="failed"),
        StreamEvent("file_edit", path=at["codex.py"], status="completed"),
        StreamEvent("file_edit", path=str(tmp_path / "declined.py"), status="declined"),
    ):
        record.note(event)
    assert record.summary() == ("given no files by --files, so what it read was not checked. "
                                "Changed: claude.py, agy.py, codex.py.")


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_lines_that_the_shell_garbles_are_judged_by_those_around_them(tmp_path: Path) -> None:
    (tmp_path / "mixed.txt").write_text("".join(f"größe {n} → café\nplain line {n}\n" for n in range(30)), encoding="utf-8")
    (tmp_path / "other.txt").write_text("größe → naïve café\n" * 30, encoding="utf-8")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Content mixed.txt,other.txt"], cwd=tmp_path,
                         capture_output=True, check=True).stdout.decode("utf-8", errors="replace")
    assert "größe" not in out
    text = said(tmp_path, scoping.count(["mixed.txt", "other.txt"], str(tmp_path)), out)
    assert "Not at all" not in text and "In part" not in text
    assert text.endswith("Cannot be told, having no plain line that is only theirs: other.txt.")


def test_a_line_seen_before_still_leads_to_the_lines_around_it(tmp_path: Path) -> None:
    for name in "ab":  # all but one line is the same in both
        (tmp_path / f"{name}.py").write_text("\n".join([*LICENCE, f"NAME = 'module {name}'", *LICENCE]), encoding="utf-8")
    scope = scoping.count(["a.py", "b.py"], str(tmp_path))
    text = said(tmp_path, scope, "a.py:6:NAME = 'module a'", (tmp_path / "a.py").read_text(encoding="utf-8"))
    assert "In part" not in text and "Not at all: b.py." in text


def test_a_number_at_the_end_of_a_line_is_not_taken_for_a_lines_own(tmp_path: Path) -> None:
    scope = given(tmp_path, a=3, b=3)
    shown = "def a_1(x):\nretries: 4\n    if x is None:"  # another text between two lines of the file
    assert "In part: a.py (1 of 20 lines)" in said(tmp_path, scope, shown)

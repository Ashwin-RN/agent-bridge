"""What `abc agent read` says a job opened (`chat/agents/reads.py`), from commands written as Codex, Claude Code,
agy and NVIDIA jobs write them: a command is counted only when its files and lines are certain, and one that is not
never makes a file "not opened"."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_bridge.chat.agents import scope as scoping
from agent_bridge.chat.agents.reads import ReadRecord
from agent_bridge.stream_events import StreamEvent
from test_abc_agent_manager import files

POWERSHELL = r'"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -Command '  # Codex's wrapper on Windows


def said(tmp_path: Path, given: list[str], *lines: str) -> str:
    record = ReadRecord(str(tmp_path))
    for n, line in enumerate(lines):
        record.note(StreamEvent("command", text=line, item_id=f"k{n}"))
        record.note(StreamEvent("command_result", text=line, item_id=f"k{n}", exit_code=0))
    return record.summary(scoping.count(given, str(tmp_path)))


def test_a_powershell_comma_list_in_codexs_wrapper_is_read_whole(tmp_path: Path) -> None:
    given = files(tmp_path, **{f"part{n}": 10 for n in range(6)})
    line = POWERSHELL + "'Get-Content part0.py,part1.py,part2.py,part3.py,part4.py,part5.py'"
    assert said(tmp_path, given, line) == "given 6 files, 60 lines; opened 6 of them, 60 lines."


def test_powershell_reads_are_counted_with_their_lines(tmp_path: Path) -> None:
    given = files(tmp_path, a=50, b=50, c=50, d=50, e=50, f=50)
    text = said(tmp_path, given,
                POWERSHELL + "\"Get-Content -LiteralPath 'a.py' -TotalCount 5\"",
                POWERSHELL + "'gc b.py | Select-Object -Skip 10 -First 5'",
                "Get-Content -Path c.py, d.py -Head 3",
                "cat e.py 2>$null; Get-Content f.py | select -First 2")
    # a: 1-5; b: 11-15; c and d: 1-3 each; e: all 50; f: 1-2
    assert text == "given 6 files, 300 lines; opened 6 of them, 68 lines."


def test_posix_reads_are_counted_with_their_lines(tmp_path: Path) -> None:
    given = files(tmp_path, a=50, b=50, c=50, d=50, e=50)
    text = said(tmp_path, given, "/bin/bash -lc 'head a.py'", "sed -n '3,4p;9p' b.py",
                "nl -ba c.py | sed -n '5,9p'", "cat -n d.py e.py 2>&1")
    # a: the first 10, head's own count; b: 3, 4 and 9; c: 5-9; d and e: all
    assert text == "given 5 files, 250 lines; opened 5 of them, 118 lines."


def test_a_command_whose_lines_abc_cannot_place_never_makes_its_files_not_opened(tmp_path: Path) -> None:
    given = files(tmp_path, a=20, b=20, c=20, d=20, e=20, f=20)
    record = ReadRecord(str(tmp_path))
    for n, line in enumerate((POWERSHELL + "'Get-Content -LiteralPath a.py -Tail 5'",
                              "Get-Content b.py | Select-Object -Last 3", "cat c.py | findstr token",
                              "cat d.py > copy.txt", "head -n 2 f.py")):
        record.note(StreamEvent("command", text=line, item_id=f"k{n}"))
    found = scoping.count(given, str(tmp_path))
    assert record.summary(found) == (
        "given 6 files, 120 lines; opened 1 of them for certain, 2 lines. Not opened: e.py. Searched 1 time. May have "
        "read more: `Get-Content -LiteralPath a.py -Tail 5` and 3 other commands.")
    data = record.data(found)
    assert data["not_opened"] == ["e.py"] and data["may_have_read"] == ["a.py", "b.py", "c.py", "d.py"]


@pytest.mark.parametrize("line", [
    "gc part*.py",
    "Get-ChildItem -Filter *.py | Get-Content",
    "foreach ($f in 'a.py','b.py') { Get-Content $f }",
    "Get-Content $env:TARGET",
    "python tools/scan.py",
    "cd $HOME; cat a.py",
    "Write-Output (Get-Content a.py)",
    'echo "$(cat a.py)"',
    "$c = Get-Content a.py",
    "sort a.py",
    'find "token" a.py',
])
def test_a_command_that_may_have_read_any_file_leaves_none_not_opened(tmp_path: Path, line: str) -> None:
    given = files(tmp_path, a=10, b=10)
    text = said(tmp_path, given, line)
    assert text == f"given 2 files, 20 lines; opened none of them for certain. May have read more: `{line}`."


def test_a_long_command_that_may_have_read_more_is_cut_short(tmp_path: Path) -> None:
    given = files(tmp_path, a=10)
    line = "python tools/scan.py " + " ".join(f"--flag-{n}" for n in range(30))
    text = said(tmp_path, given, line)
    assert text.endswith("May have read more: `" + line[:79] + "…`.")


def test_a_searched_file_is_not_said_to_be_not_opened(tmp_path: Path) -> None:
    given = files(tmp_path, a=10, b=10, c=10)
    record = ReadRecord(str(tmp_path))
    record.note(StreamEvent("command", text="rg -n token a.py", item_id="k1"))
    record.note(StreamEvent("tool_call", tool="Grep", input={"pattern": "token", "path": given[1]}, item_id="g1"))
    assert record.summary(scoping.count(given, str(tmp_path))) == (
        "given 3 files, 30 lines; opened none of them for certain. Not opened: c.py. Searched 2 times.")
    # agy's search of every file: none is said not to be opened
    assert said(tmp_path, given, "findstr /s /n token *") == (
        "given 3 files, 30 lines; opened none of them for certain. Searched 1 time.")


def test_a_failed_line_of_several_files_may_have_read_them(tmp_path: Path) -> None:
    given = files(tmp_path, a=10, b=10, c=10)
    record = ReadRecord(str(tmp_path))
    for event in (  # b.py missing would fail the line after a.py was read; a lone read that failed read nothing
        StreamEvent("command", text=POWERSHELL + "'Get-Content a.py,b.py'", item_id="k1"),
        StreamEvent("command_result", text=POWERSHELL + "'Get-Content a.py,b.py'", item_id="k1", exit_code=1),
        StreamEvent("command", text="cat c.py", item_id="k2"),
        StreamEvent("command_result", text="cat c.py", item_id="k2", exit_code=1),
    ):
        record.note(event)
    assert record.summary(scoping.count(given, str(tmp_path))) == (
        "given 3 files, 30 lines; opened none of them for certain. Not opened: c.py.")


def test_a_listing_of_names_is_no_read(tmp_path: Path) -> None:
    given = files(tmp_path, a=10, b=10)
    text = said(tmp_path, given, POWERSHELL + "'rg --files -g a.py'", "git -c core.quotepath=off status --short",
                "Get-ChildItem -Force -Name | Sort-Object")
    assert text == "given 2 files, 20 lines; opened 0 of them, 0 lines. Not opened: a.py, b.py. Searched 1 time."


def test_a_read_after_or_may_not_have_run(tmp_path: Path) -> None:
    given = files(tmp_path, a=10, b=10)
    text = said(tmp_path, given, "ls a.py || cat a.py")
    assert text == ("given 2 files, 20 lines; opened none of them for certain. Not opened: b.py. May have read more: "
                    "`ls a.py || cat a.py`.")


def test_a_read_after_a_cd_in_an_earlier_call_is_not_placed_for_certain(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    given = files(tmp_path / "sub", g=10) + files(tmp_path, h=10)
    record = ReadRecord(str(tmp_path))
    for n, line in enumerate(("cd sub", "cat g.py", f"cat {tmp_path / 'h.py'}")):  # Claude Code's shell keeps the cd
        record.note(StreamEvent("tool_call", tool="Bash", input={"command": line}, item_id=f"b{n}"))
    assert record.summary(scoping.count(given, str(tmp_path))) == (
        "given 2 files, 20 lines; opened 1 of them for certain, 10 lines. May have read more: `cat g.py`.")


def test_a_file_read_where_abc_finds_none_leaves_no_file_not_opened(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    given = files(tmp_path / "sub", g=10) + files(tmp_path, h=10)
    text = said(tmp_path, given, POWERSHELL + "'Get-Content g.py'")  # it ran in sub, which abc was not told
    assert text == ("given 2 files, 20 lines; opened none of them for certain. Read g.py, not found where abc "
                    "looked, so it may have read more.")

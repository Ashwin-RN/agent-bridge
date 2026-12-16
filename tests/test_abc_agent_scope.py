"""The load of an abc job counted before it starts, and what the job really opened (`chat/agents/scope.py`,
`reads.py`), through the manager as the command reaches it."""

from __future__ import annotations

from pathlib import Path
import pytest

from agent_bridge.chat.agents import scope as scoping
from agent_bridge.chat.agents import replies
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.agents.reads import ReadRecord
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.stream_events import StreamEvent
from test_abc_agent_manager import Routes, files, make_manager, ready, request, settle, turn


async def test_a_load_over_the_limit_is_refused_with_a_balanced_split(tmp_path: Path) -> None:
    given = files(tmp_path, big=90, mid=50, small=30, tiny=20)
    manager = make_manager(tmp_path, Routes(), [], line_limit=100)
    with pytest.raises(AgentError) as refused:
        await manager.start(request(tmp_path, files=tuple(given)))
    text = str(refused.value)
    assert "4 files, 190 lines" in text and "the limit is 100 lines" in text and "--whole" in text
    jobs = [line for line in text.splitlines() if line.strip().startswith("job ")]
    sizes = [int(line.split("(")[1].split(" ")[0].replace(",", "")) for line in jobs]
    assert len(jobs) == 2 and max(sizes) <= 100 and sum(sizes) == 190
    assert "big.py" in jobs[0] and "big.py" not in jobs[1]
    assert manager.jobs == {}
    await manager.close()


async def test_whole_starts_the_job_over_the_limit_all_the_same(tmp_path: Path) -> None:
    given = files(tmp_path, big=150)
    route = ScriptedOrchestrator(ready("dontAsk"), [turn("t1", "ok")])
    manager = make_manager(tmp_path, Routes(claude=[route]), [], line_limit=100)
    job = await manager.start(request(tmp_path, files=tuple(given), whole=True))
    assert "1 file, 150 lines" in replies.started(job, manager.max_running)[0]
    await settle(manager, job.id)
    await manager.close()


def test_a_file_over_the_limit_alone_is_cut_into_parts_of_itself(tmp_path: Path) -> None:
    given = files(tmp_path, huge=250)
    found = scoping.count(given, str(tmp_path))
    groups = scoping.split(found, 100)
    assert [[name for name, _ in group] for group in groups] == [["huge.py:1-84"], ["huge.py:85-168"],
                                                                  ["huge.py:169-250"]]
    again = scoping.count([str(tmp_path / "huge.py") + ":85-168"], str(tmp_path))
    assert again.total == 84 and again.files[0].named == "huge.py:85-168"


def test_folders_are_walked_without_tool_folders_or_files_that_are_not_text(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "a.py").write_text("x\ny\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "b.txt").write_text("one line, no end", encoding="utf-8")
    (tmp_path / "src" / "logo.png").write_bytes(b"\x89PNG\0\0\0")
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "a.pyc").write_text("1\n2\n3\n", encoding="utf-8")
    found = scoping.count(["src", "missing.py"], str(tmp_path))
    assert sorted(one.shown for one in found.files) == [str(Path("src/pkg/a.py")), str(Path("src/pkg/b.txt"))]
    assert found.total == 3 and found.not_text == 1 and found.missing == ["missing.py"]


def test_what_a_job_opened_is_counted_from_its_steps(tmp_path: Path) -> None:
    given = files(tmp_path, a=3000, b=40, c=10, d=8)
    record = ReadRecord(str(tmp_path))
    for event in (
        StreamEvent("tool_call", tool="Read", input={"file_path": given[0]}, item_id="1"),  # Claude Code: 2,000 lines
        StreamEvent("tool_call", tool="Read", input={"file_path": given[0], "offset": 1500, "limit": 1000}, item_id="2"),
        StreamEvent("command", text="sed -n '5,14p' b.py", item_id="3"),
        StreamEvent("command", text="sed -n '10,19p' b.py", item_id="4"),
        StreamEvent("command", text="powershell -Command \"Get-Content c.py -TotalCount 4\"", item_id="5"),
        StreamEvent("command_result", text="powershell -Command \"Get-Content c.py -TotalCount 4\"", item_id="5"),
        StreamEvent("tool_call", tool="Grep", input={"pattern": "token", "path": "d.py"}, item_id="6"),
        StreamEvent("command", text="rg -n token d.py", item_id="7"),
        StreamEvent("command", text="python tools/scan.py", item_id="8"),
        StreamEvent("tool_call", tool="view_file", input={"AbsolutePath": "/" + str(tmp_path / "other.txt"),
                                                         "StartLine": 2, "EndLine": 3}, item_id="9"),
    ):
        record.note(event)
    (tmp_path / "other.txt").write_text("1\n2\n3\n4\n", encoding="utf-8")
    text = record.summary(scoping.count(given, str(tmp_path)))
    # a: 1-2000 and 1500-2499, once each line; b: 5-19; c: 1-4; d only searched
    assert text.startswith("given 4 files, 3,058 lines; opened 3 of them, 2,518 lines; also opened 1 file not given, "
                           "2 lines: other.txt.")
    assert "Not opened: d.py." in text and "Searched 2 times." in text
    assert "1 shell command ran that abc cannot read for files (such as `python tools/scan.py`)" in text


def test_a_read_job_that_changed_a_file_says_so(tmp_path: Path) -> None:
    record = ReadRecord(str(tmp_path))
    record.note(StreamEvent("file_edit", path=str(tmp_path / "x.py"), status="completed"))
    record.note(StreamEvent("file_edit", path=str(tmp_path / "y.py"), status="declined"))
    assert record.summary(None) == "given no files; opened no file. Changed: x.py."


def test_a_read_that_failed_opened_nothing_and_any_other_command_makes_the_count_uncertain(tmp_path: Path) -> None:
    given = files(tmp_path, a=10, b=10, c=10)
    record = ReadRecord(str(tmp_path))
    for event in (
        StreamEvent("tool_call", tool="Read", input={"file_path": given[0]}, item_id="1"),
        StreamEvent("tool_result", item_id="1", status="error", output="File does not exist."),
        StreamEvent("command", text="cat b.py", item_id="2"),
        StreamEvent("command_result", text="cat b.py", item_id="2", exit_code=1),
        StreamEvent("command", tool="run_command", text="Reading c.py", input=None, item_id="3"),  # agy's title only
        StreamEvent("command_result", tool="run_command", text="Reading c.py", input={"CommandLine": "type c.py"},
                    item_id="3", exit_code=0),
        StreamEvent("command", text="cd src && python scan.py", item_id="4"),
    ):
        record.note(event)
    text = record.summary(scoping.count(given, str(tmp_path)))
    assert text.startswith("given 3 files, 30 lines; opened 1 of them, 10 lines.") and "Not opened: a.py, b.py." in text
    assert "1 shell command ran that abc cannot read for files (such as `cd src && python scan.py`)" in text

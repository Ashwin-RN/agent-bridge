"""The load of an abc job counted before it starts, and what the job really opened (`chat/agents/scope.py`,
`reads.py`), through the manager as the command reaches it."""

from __future__ import annotations

from pathlib import Path
import pytest

from agent_bridge.chat.agents import scope as scoping
from agent_bridge.chat.agents import replies, wire
from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.scripted import ScriptedOrchestrator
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


def test_a_part_from_line_0_counts_from_line_1(tmp_path: Path) -> None:
    files(tmp_path, a=20)
    found = scoping.count(["a.py:0-10"], str(tmp_path))
    assert found.total == 10 and found.files[0].named == "a.py:1-10"


def test_the_folder_of_the_windows_own_requests_is_not_counted(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    own = tmp_path / wire.DROP_FOLDER / "4312"
    own.mkdir(parents=True)
    (own.parent / ".gitignore").write_text("*\n", encoding="utf-8")
    (own / "1.req").write_text("{}\n", encoding="utf-8")
    assert [one.shown for one in scoping.count(["."], str(tmp_path)).files] == ["a.py"]

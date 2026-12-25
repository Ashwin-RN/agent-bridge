"""`abc page` of a file in the project, asked about more than once. The real worker (`chat/pages/work.py`) reads real
files in a process of its own; a line around it counts how often it looks for a file's text, which takes seconds in a
big PDF."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from test_abc_page_extract import docx, pdf

from agent_bridge.chat.agents.job import AgentError
from agent_bridge.chat.pages import answer as answering

COUNTED = r'''
import sys
from agent_bridge.chat import tools_policy
from agent_bridge.chat.pages import extract, work
tools_policy.MANAGED_DIRS, tools_policy._registry_values = {}, list
find_text = extract.read
def counted(*given):
    with open(sys.argv[1], "a", encoding="utf-8") as reads:
        reads.write(given[3] + "\n")
    return find_text(*given)
extract.read = counted
work.main()
'''
FILLER = [f"Line {n} talks about colours and weather and nothing else at all." for n in range(40)]


def a_pdf(fact: str) -> bytes:
    return b"%PDF-1.4\n" + pdf(*[FILLER] * 6, ["Deposits", fact])  # `pdf` leaves the first line out


def a_word_file(fact: str) -> bytes:
    return docx("".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in [*FILLER * 6, "Deposits", fact]))


@pytest.fixture
def reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], int]:
    script, log = tmp_path / "counted.py", tmp_path / "reads.txt"
    script.write_text(COUNTED, encoding="utf-8")
    log.write_text("", encoding="utf-8")
    (tmp_path / "claude").mkdir()
    (tmp_path / "project").mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(answering, "WORKER", [sys.executable, str(script), str(log)])
    return lambda: len(log.read_text(encoding="utf-8").splitlines())


async def ask(tmp_path: Path, file: Path, **args: object) -> str:
    text, _ = await answering.answer({"source": str(file), **args}, root=str(tmp_path / "project"),
                                     state_dir=tmp_path / "state", window="w1")
    return text


@pytest.mark.parametrize(("name", "make"), [("report.pdf", a_pdf), ("report.docx", a_word_file)])
async def test_the_text_of_a_document_is_found_once_until_its_content_changes(
        tmp_path: Path, reads: Callable[[], int], name: str, make: Callable[[str], bytes]) -> None:
    file = tmp_path / "project" / name
    file.write_bytes(make("The deposit is 1450 pounds."))
    before = file.stat()
    first = await ask(tmp_path, file, question="how much is the deposit")
    assert "1450" in first
    again = await ask(tmp_path, file, question="how much is the deposit")
    assert [line for line in again.splitlines() if "deposit is" in line] == [
        line for line in first.splitlines() if "deposit is" in line]
    assert "Line 0 talks" in await ask(tmp_path, file, lines="1-3")
    assert reads() == 1
    file.write_bytes(make("The deposit is 2360 pounds."))
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))  # as two quick writes can leave it on Windows
    assert file.stat().st_mtime_ns == before.st_mtime_ns
    changed = await ask(tmp_path, file, question="how much is the deposit")
    assert "2360" in changed and "1450" not in changed
    assert reads() == 2


async def test_a_document_denied_since_is_refused_though_its_text_is_kept(tmp_path: Path,
                                                                          reads: Callable[[], int]) -> None:
    file = tmp_path / "project" / "report.pdf"
    file.write_bytes(a_pdf("The deposit is 1450 pounds."))
    assert "1450" in await ask(tmp_path, file, question="deposit")
    rule = "Read(//" + file.as_posix().replace(":", "", 1).lstrip("/") + ")"
    (tmp_path / "claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": [rule]}}), encoding="utf-8")
    with pytest.raises(AgentError, match="permission rules deny"):
        await ask(tmp_path, file, question="deposit")


async def test_a_plain_text_file_leaves_no_copy(tmp_path: Path, reads: Callable[[], int]) -> None:
    file = tmp_path / "project" / "notes.txt"
    file.write_text("The deposit is 1450 pounds.\n", encoding="utf-8")
    for _ in range(2):
        assert "1450" in await ask(tmp_path, file, question="deposit")
    assert reads() == 2
    assert not [path for path in (tmp_path / "state").rglob("*") if path.is_file()]

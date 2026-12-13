"""`inspect` through the real `abc-tools` server: several looks in one call, numbered lines, what was left out and
how to ask for it."""

from __future__ import annotations

import re
from pathlib import Path

from toolsvc_client import project, text, tools_server


def _module(lines: int) -> str:
    body = [f"value_{n} = {n}" for n in range(1, lines + 1)]
    body[699] = "def late_function(a, b):"
    body[700] = "    return a + b"
    return "\n".join(body) + "\n"


async def test_a_list_of_looks_answers_each_and_one_failure_does_not_stop_the_others(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "pkg").mkdir()
    (root / "pkg" / "a.py").write_text("first\nsecond\nthird\nfourth\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text("alpha\nneedle here\nomega\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        result = await client.call_tool("inspect", {"requests": [
            {"path": "pkg/a.py", "start": 2, "end": 3},
            {"path": "pkg/missing.py"},
            {"path": "pkg", "find": "needle", "context": 1},
        ]})
    out = text(result)
    assert not result.is_error
    sections = out.split("\n\n")
    assert sections[0].splitlines() == ["## 1. pkg/a.py, lines 2-3 of 4", "2: second", "3: third"]
    assert sections[1] == "## 2. pkg/missing.py: no such file or folder"
    assert sections[2].splitlines() == ["## 3. find in pkg: 1 matching lines in 1 files", "pkg/b.py",
                                        "1- alpha", "2: needle here", "3- omega"]


async def test_a_long_file_says_what_was_left_out_and_the_next_call_brings_it(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "big.py").write_text(_module(1200), encoding="utf-8")
    async with tools_server(root, state) as client:
        first = text(await client.call_tool("inspect", {"requests": [{"path": "big.py"}]}))
        note = re.search(r"\[lines (\d+)-(\d+) not shown; ask with start=(\d+)\]", first)
        assert note is not None, first
        assert "700 late_function" in first  # the definitions in the part left out, by line
        rest = text(await client.call_tool("inspect", {"requests": [
            {"path": "big.py", "start": int(note.group(3)), "end": int(note.group(2))}]}))
    shown = [int(line.split(":")[0]) for line in first.splitlines()[1:] if re.match(r"^\d+: ", line)]
    more = [int(line.split(":")[0]) for line in rest.splitlines()[1:] if re.match(r"^\d+: ", line)]
    assert shown + more == list(range(1, 1201))
    assert "700: def late_function(a, b):" in rest


async def test_a_symbol_comes_back_whole_with_line_numbers(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    (root / "svc.py").write_text(
        "import os\n\n\nclass Worker:\n    limit = 3\n\n    @staticmethod\n    def run(job,\n            retries=2):\n"
        "        if job:\n            return job\n\n        return None\n\n    def stop(self):\n        pass\n",
        encoding="utf-8")
    (root / "web.ts").write_text(
        "export async function handle(req: Request): Promise<string> {\n  const s = '}';\n  if (req) {\n"
        "    return s;\n  }\n  return '';\n}\n\nexport const other = 1;\n", encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [
            {"path": ".", "symbol": "Worker.run"}, {"path": "web.ts", "symbol": "handle"}]}))
    assert ("svc.py, lines 7-13\n7:     @staticmethod\n8:     def run(job,\n9:             retries=2):\n"
            "10:         if job:\n11:             return job\n12: \n13:         return None") in out
    assert "def stop" not in out
    assert "web.ts, lines 1-7\n1: export async function handle" in out
    assert "7: }" in out and "other" not in out


async def test_a_binary_file_is_named_not_shown(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    data = b"\x89PNG\x00\x00binary-payload" * 10
    (root / "blob.bin").write_bytes(data)
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [{"path": "blob.bin"},
                                                                   {"path": ".", "find": "binary-payload"}]}))
    assert "binary-payload" not in out
    assert f"blob.bin: a binary file of {len(data)} bytes; not shown" in out
    assert "1 binary files" in out


async def test_one_call_is_capped_in_total_and_says_so(tmp_path: Path) -> None:
    root, state = project(tmp_path)
    for n in range(4):
        (root / f"wide{n}.txt").write_text(("x" * 300 + "\n") * 400, encoding="utf-8")
    async with tools_server(root, state) as client:
        out = text(await client.call_tool("inspect", {"requests": [{"path": f"wide{n}.txt"} for n in range(4)]}))
    assert len(out) < 32_000
    assert "left out to keep this result small; ask with start=" in out
    assert "reached its limit" in out
    assert "## 4. wide3.txt" in out  # the last request is still named

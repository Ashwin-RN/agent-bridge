"""The prompt history's file is cut back to what is recalled once it holds twice that, when it is read."""

from __future__ import annotations

import json
from pathlib import Path

from agent_bridge.chat import history
from agent_bridge.chat.history import History


def test_a_history_file_twice_what_is_recalled_is_cut_back_when_read_and_recalls_the_same(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    texts = [f"message {n}" for n in range(2 * history.KEEP + 5)]
    path.write_text("".join(json.dumps({"text": t}) + "\n" for t in texts), encoding="utf-8")
    first = History(path)
    assert first.entries == texts[-history.KEEP:]
    assert len(path.read_text(encoding="utf-8").splitlines()) == history.KEEP
    first.add("one more")
    assert History(path).entries == [*texts[-history.KEEP + 1:], "one more"]
    assert [p.name for p in tmp_path.iterdir()] == ["history.jsonl"]


def test_a_history_file_under_twice_what_is_recalled_is_left_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    body = "".join(json.dumps({"text": f"m{n}"}) + "\n" for n in range(2 * history.KEEP))
    path.write_text(body, encoding="utf-8")
    assert len(History(path).entries) == history.KEEP and path.read_text(encoding="utf-8") == body

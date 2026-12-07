"""The prompt history: `<state dir>/chat/history.jsonl`, one `{"text": ...}` record per line."""

from __future__ import annotations

import json
from pathlib import Path

from agent_bridge.config import state_dir_from_env

KEEP = 1000


def default_history_path() -> Path:
    return state_dir_from_env() / "chat" / "history.jsonl"


class History:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: list[str] = self._load()

    def _load(self) -> list[str]:
        if self.path is None:
            return []
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return []
        entries: list[str] = []
        for line in raw.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and isinstance(record.get("text"), str):
                entries.append(record["text"])
        return entries[-KEEP:]

    def add(self, text: str) -> None:
        if not text.strip() or (self.entries and self.entries[-1] == text):
            return
        self.entries.append(text)
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
        except OSError:
            pass  # the history is a convenience; a read-only folder must not stop the chat

"""The prompt history: `<state dir>/chat/history.jsonl`, one `{"text": ...}` record per line."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

from agent_bridge.chat.mcp_edit import mcp_kind, private_line
from agent_bridge.chat.settings import locked
from agent_bridge.config import state_dir_from_env

KEEP = 1000


def default_history_path() -> Path:
    return state_dir_from_env() / "chat" / "history.jsonl"


def _secret(text: str) -> bool:
    """Whether it may hold a secret value: it has an `/mcp` or a `/private` line."""
    return mcp_kind(text) is not None or private_line(text)


class History:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: list[str] = self._load()

    def _load(self) -> list[str]:
        if self.path is None:
            return []
        entries, lines = self._read()
        if lines > 2 * KEEP:
            entries = self._trim()
        return entries[-KEEP:]

    def _read(self) -> tuple[list[str], int]:
        """The texts the file holds, oldest first, and how many lines it has."""
        assert self.path is not None
        try:
            raw = self.path.read_text(encoding="utf-8", errors="replace")  # one damaged character must not stop abc
        except OSError:
            return [], 0
        entries: list[str] = []
        lines = raw.splitlines()
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and isinstance(record.get("text"), str) and not _secret(record["text"]):
                entries.append(record["text"])  # a text with an /mcp line is never recalled (it may hold secrets)
        return entries, len(lines)

    def _trim(self) -> list[str]:
        """The file cut back to what is recalled, once it holds twice that; one that cannot be written stays. It is
        read again and written under the lock a message is added under, so one another window adds meanwhile is
        kept. The texts it holds after."""
        assert self.path is not None
        with locked(self.path):
            entries, _ = self._read()
            temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            try:
                temp.write_text("".join(json.dumps({"text": text}, ensure_ascii=False) + "\n"
                                        for text in entries[-KEEP:]), encoding="utf-8")
                os.replace(temp, self.path)
            except OSError:
                with contextlib.suppress(OSError):
                    temp.unlink(missing_ok=True)
        return entries

    def add(self, text: str) -> None:
        if not text.strip() or (self.entries and self.entries[-1] == text) or _secret(text):
            return  # never kept, in memory or on disk
        self.entries.append(text)
        if self.path is None:
            return
        try:
            with locked(self.path), open(self.path, "a", encoding="utf-8") as fh:  # not while another window trims it
                fh.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
        except OSError:
            pass  # the history is a convenience; a read-only folder must not stop the chat

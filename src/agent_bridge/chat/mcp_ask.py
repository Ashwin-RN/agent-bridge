"""`/mcp add` and `/mcp remove` in abc's window (contract rule 16): one change at a time, asked of the agent
(`preparing`), put to the user with what the agent would do (`asking`), then carried out (`applying`). The typed line is
never kept, queued or sent; a change dropped before Yes is said once, and whatever comes for it later shows nothing."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from agent_bridge.chat import images, mcp_edit
from agent_bridge.chat.contract import (
    CallFailed, Capabilities, McpChange, McpChanged, McpChangeReady, Notice, OrchestratorError)

TITLE = {"add": "Add the MCP server {name}?", "remove": "Remove the MCP server {name}?"}
REPLACES, NOT_DONE = "Replaces the server of that name.", "Nothing was changed."
NO_EDIT = "This session cannot add or remove the agent's MCP servers."
ONE_PLACE = "This agent keeps its MCP servers in one place: leave out --scope."
SCOPES = "--scope takes one of: {scopes}."
NOT_ASKED = "That MCP change is no longer asked about. Nothing was changed."
GONE = "The MCP change was not made: the window moved to another session before it was confirmed."
ENDED = "The MCP change was not made: the session ended before it was confirmed."
UNCONFIRMED = "The session ended before the agent confirmed the MCP change."


class McpAsk:
    def __init__(self, tell: Callable[[Any], None]) -> None:
        self.tell = tell
        self.change: McpChange | None = None
        self.stage: str | None = None
        self.change_id: str | None = None

    async def prepare(self, orchestrator: Any, caps: Capabilities, text: str, kind: str, refusal: str | None) -> None:
        """The typed line, parsed and asked of the agent; a line it cannot be is refused with why (`refusal`: the
        window's own reason, a turn running or a switch on its way)."""
        if kind != mcp_edit.EDIT:
            raise OrchestratorError(mcp_edit.MCP_IN_MESSAGE if kind == mcp_edit.MIXED else mcp_edit.USAGE)
        if refusal:
            raise OrchestratorError(refusal)
        try:
            change = mcp_edit.parse(images.without_marks(text))  # an image's mark changes nothing about the line
        except mcp_edit.McpParseError as exc:
            raise OrchestratorError(f"{exc}\n{mcp_edit.USAGE}") from exc
        if not caps.mcp_edit:
            raise OrchestratorError(NO_EDIT)
        scopes = [choice.id for choice in caps.mcp_scopes]
        if change.scope is not None and change.scope not in scopes:
            raise OrchestratorError(SCOPES.format(scopes=", ".join(scopes)) if scopes else ONE_PLACE)
        if self.stage is not None:
            raise OrchestratorError(mcp_edit.MCP_BUSY)
        self.change, self.stage, self.change_id = change, "preparing", None
        try:
            await orchestrator.prepare_mcp_change(change)
        except OrchestratorError:
            self.stage = None
            raise

    def on(self, event: Any) -> Any:
        """What the window is told of an event about a change: None for one no longer asked about."""
        if isinstance(event, McpChangeReady):
            if self.stage != "preparing" or self.change is None:
                return None
            self.stage, self.change_id = "asking", event.change_id
            extra = (REPLACES,) if self.change.action == "add" and event.replaces else ()
            title = TITLE[self.change.action].format(name=self.change.name)
            return dataclasses.replace(event, lines=(title, *event.lines, *extra))
        if isinstance(event, McpChanged):
            if self.stage != "applying" or event.change_id != self.change_id:
                return None
        elif isinstance(event, CallFailed):
            if self.stage != ("preparing" if event.call == mcp_edit.PREPARE else "applying"):
                return None
        self.stage = None
        return event

    async def apply(self, orchestrator: Any, change_id: str) -> None:
        if self.stage != "asking" or self.change_id != change_id:
            raise OrchestratorError(NOT_ASKED)
        self.stage = "applying"
        try:
            await orchestrator.apply_mcp_change(change_id)
        except OrchestratorError:
            self.stage = None
            raise

    def drop(self, change_id: str) -> None:
        if self.stage == "asking" and self.change_id == change_id:
            self.stage = None
            self.tell(Notice(NOT_DONE))

    def gone(self, ended: bool) -> None:
        """The session the change was asked in is left (`ended` False) or has ended: it is not made unconfirmed."""
        if self.stage is not None and (ended or self.stage != "applying"):
            self.tell(Notice(UNCONFIRMED if self.stage == "applying" else ENDED if ended else GONE))
            self.stage = None

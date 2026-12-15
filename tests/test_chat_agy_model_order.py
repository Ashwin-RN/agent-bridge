"""abc's agy route: agy's Orchestrators in the model list, played against the `tools` recording (agy 1.5.27) with
`tests/rpc_standin.py`, as in `test_chat_agy.py`. No test starts the real agy."""

from __future__ import annotations

from pathlib import Path

from agent_bridge.chat.model_grid import arrange
from test_chat_agy import AgySession


async def test_agys_orchestrators_come_last_with_a_line_naming_their_planner(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    models = arrange((await s.ready()).capabilities.models, None)[0]
    await s.close()
    ids = [m.id for m in models]
    assert ids == ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "claude-opus-5-5", "claude-sonnet-5-5",
                   "gemini-pro-orchestrator-neon", "gemini-pro-orchestrator", "gemini-pro-orchestrator-argon"]
    others, orchestrators = models[:5], models[5:]
    assert [m.label for m in orchestrators] == ["Orchestrator (Neon)", "Orchestrator (Carbon)",
                                                "Orchestrator (Argon)"]  # agy's own labels, kept
    for model, planner in zip(orchestrators, ("Neon", "Carbon", "Argon")):
        assert model.efforts == () and planner in model.description
        assert "plans" in model.description and "\n" not in model.description
    assert all(m.description == "" for m in others)

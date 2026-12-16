"""abc's agy route: agy's Orchestrators in the model list, played against the `tools` recording (agy 1.5.27) with
`tests/rpc_standin.py`, as in `test_chat_agy.py`. No test starts the real agy."""

from __future__ import annotations

from pathlib import Path

from test_chat_agy import AgySession


async def test_agys_orchestrators_have_a_line_naming_their_planner(tmp_path: Path) -> None:
    s = AgySession(tmp_path, "tools")
    models = (await s.ready()).capabilities.models
    await s.close()
    orchestrators = [m for m in models if "Orchestrator" in m.label]  # the window puts these last (`dialog.rs`)
    others = [m for m in models if m not in orchestrators]
    assert [m.id for m in others] == ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "claude-opus-5-5",
                                      "claude-sonnet-5-5"]
    assert [m.id for m in orchestrators] == ["gemini-pro-orchestrator-neon", "gemini-pro-orchestrator",
                                             "gemini-pro-orchestrator-argon"]
    assert [m.label for m in orchestrators] == ["Orchestrator (Neon)", "Orchestrator (Carbon)",
                                                "Orchestrator (Argon)"]  # agy's own labels, kept
    for model, planner in zip(orchestrators, ("Neon", "Carbon", "Argon")):
        assert model.efforts == () and planner in model.description
        assert "plans" in model.description and "\n" not in model.description
    assert all(m.description == "" for m in others)

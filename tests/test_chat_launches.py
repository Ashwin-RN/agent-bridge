"""A sub-agent of any company reads, asks and opens like the agent's own."""

from __future__ import annotations


import pytest

from agent_bridge.chat import launches
from agent_bridge.chat.contract import ApprovalRequested
from agent_bridge.model_homes import misplaced


@pytest.mark.parametrize("backend,model,home", [("nvidia", "hydrogen", "neon"), ("codex", "sonnet", "claude"),
                                                ("claude", "gpt-6.3-astra", "codex")])
def test_a_model_sent_to_the_wrong_company_is_told_where_it_lives(backend: str, model: str, home: str) -> None:
    assert f"backend='{home}'" in (misplaced(backend, model) or "")


def test_a_model_at_home_or_unknown_goes_through() -> None:
    assert not any(misplaced(*pair) for pair in (("neon", "hydrogen"), ("codex", "gpt-6.3-astra"), ("claude", "opus"),
                                                 ("codex", "something-new"), ("nvidia", None)))


def test_the_question_for_any_other_tool_is_as_it_came() -> None:
    request = ApprovalRequested("r1", "command", "Bash", (), "Bash", {"command": "ls"})
    assert launches.asked(request) is request

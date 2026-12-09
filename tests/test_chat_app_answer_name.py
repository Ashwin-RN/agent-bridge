"""A sub-agent's answer in the conversation when its name comes only after the answer (contract rule 14): the line
saying whose it is takes the name then. The events are made up and pushed through the scripted stand-in, in the
shapes the Codex route gives them when its `thread/read` reply comes after the run has ended."""

from __future__ import annotations

from test_chat_app import SIZE, make, rows, screen_text, started, wait_until
from test_chat_subagent_events import agent

from agent_bridge.chat.contract import TaskAnswer
from agent_bridge.chat.transcript import TaskAnswerRow


async def test_an_answer_posted_before_the_name_came_says_whose_it_is_with_the_name_once_it_comes() -> None:
    app, orch = make()
    async with app.run_test(size=SIZE) as pilot:
        await started(pilot, app)
        orch.push(agent("started", "c1"), agent("started", "c2", label="beta"))
        orch.push(TaskAnswer("c1", "alpha", None, "alpha"), agent("finished", "c1"))
        orch.push(TaskAnswer("c2", "beta", "Halley", "beta"), agent("finished", "c2", label="beta", name="Halley"))
        await wait_until(pilot, lambda: len(rows(app, TaskAnswerRow)) == 2)
        first, second = rows(app, TaskAnswerRow)
        assert first.who == "Codex sub-agent alpha"
        orch.push(agent("finished", "c1", name="Darwin"))  # the late nickname of c1 alone
        await wait_until(pilot, lambda: "Darwin" in first.who)
        assert first.who == "Codex sub-agent Darwin (alpha)"
        assert second.who == "Codex sub-agent Halley (beta)"  # another task's answer is left as it was
        await wait_until(pilot, lambda: "Codex sub-agent Darwin (alpha) answered" in screen_text(app))
        assert "Codex sub-agent alpha answered" not in screen_text(app)

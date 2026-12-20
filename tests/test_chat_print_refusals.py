"""`abc -p` and a setting of the start the agent refuses, from the second review of print mode: what the stderr line
says (nothing sent, or the turn stopped) and the JSON of such a run. (That agy is written no prompt after it refused
the start mode is agy's own hold, covered by its tests.) The route is the scripted stand-in; no agent CLI starts."""

from __future__ import annotations

import asyncio
import json

from test_chat_print import act, go, ready, started, turn, until

from agent_bridge.chat.contract import CallFailed, SessionOptions
from agent_bridge.chat.scripted import ScriptedOrchestrator

REFUSAL = "agy refused the mode: plan mode is off today"


class _RefusedAtStart(ScriptedOrchestrator):
    async def start(self, options: SessionOptions) -> None:
        await super().start(options)
        self._queue.put_nowait(CallFailed("set_mode", REFUSAL))


async def test_a_setting_refused_before_the_message_says_nothing_was_sent() -> None:
    orch = _RefusedAtStart(ready(), [turn("t1", act("message", text="never"))])
    result, out, err = await go(orch)
    assert result.code == 1 and out == ""
    assert f"abc: {REFUSAL}. Nothing was sent.\n" in err
    assert not orch.called("send")


async def test_a_setting_refused_after_the_message_says_the_turn_is_stopped() -> None:
    orch = ScriptedOrchestrator(ready(), [turn("t1", act("message", text="never"))], delay=30)
    run = asyncio.create_task(go(orch))
    await until(started(orch))
    await asyncio.sleep(0.05)
    orch.push(CallFailed("set_mode", REFUSAL))
    result, out, err = await run
    assert result.code == 1 and out == ""
    assert f"abc: {REFUSAL}. The turn is stopped.\n" in err
    assert orch.called("interrupt")


async def test_the_json_of_a_run_whose_setting_was_refused_is_a_failure_that_says_why() -> None:
    result, out, _ = await go(_RefusedAtStart(ready(), [turn("t1", act("message", text="never"))]),
                              output_format="json")
    record = json.loads(out)
    assert result.code == 1
    assert record["status"] == "failed" and record["is_error"] is True
    assert record["error"] == f"{REFUSAL}. Nothing was sent."
    assert record["result"] == "" and record["turns"] == 0


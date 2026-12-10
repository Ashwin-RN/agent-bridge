"""`abc -p` stopped by Ctrl+C, from the second review of print mode: the session is closed even when the route's
interrupt never returns (Claude Code writing its interrupt to an agent that no longer reads its input would wait for
ever), as the interrupt is given INTERRUPT_SECONDS; and the JSON of a stopped run says why in its error. The route
is the scripted stand-in; no agent CLI starts."""

from __future__ import annotations

import asyncio
import io
import json

import pytest
from test_chat_print import LIMIT, act, ready, started, until

from agent_bridge.chat import printmode
from agent_bridge.chat.contract import SessionOptions, TurnStarted
from agent_bridge.chat.printmode import EXIT_INTERRUPTED, run_print
from agent_bridge.chat.scripted import ScriptedOrchestrator


class _InterruptHangs(ScriptedOrchestrator):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.unstick = asyncio.Event()  # set only when the test has failed, so the stuck run can end

    async def interrupt(self) -> None:
        self.calls.append(type(self.calls[0])("interrupt"))
        await self.unstick.wait()  # never returns while the test runs


async def test_an_interrupt_that_never_returns_still_lets_the_session_close(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(printmode, "INTERRUPT_SECONDS", 0.2)
    orch = _InterruptHangs(ready(), [[TurnStarted("t1"), act("message", text="Halfway.")]])  # a turn that never ends
    out, err = io.StringIO(), io.StringIO()
    run = asyncio.create_task(run_print(orch, SessionOptions(cwd="/work"), "go", out=out, err=err, settle=0.05))
    await until(started(orch))
    await asyncio.sleep(0.1)
    run.cancel()  # what Ctrl+C does to the run
    done, _ = await asyncio.wait({run}, timeout=LIMIT)  # waits without cancelling: the close takes a cancel back
    if not done:
        orch.unstick.set()
        await run
        pytest.fail("the run did not end while the interrupt hung")
    result = run.result()
    assert result.code == EXIT_INTERRUPTED
    assert orch.called("interrupt") and orch.called("close")


async def test_the_json_of_a_run_stopped_by_ctrl_c_says_why_in_its_error() -> None:
    orch = ScriptedOrchestrator(ready(), [[TurnStarted("t1"), act("message", text="Halfway.")]])
    out, err = io.StringIO(), io.StringIO()
    run = asyncio.create_task(run_print(orch, SessionOptions(cwd="/work"), "go", output_format="json", out=out,
                                        err=err, settle=0.05))
    await until(started(orch))
    await asyncio.sleep(0.1)
    run.cancel()
    result = await asyncio.wait_for(run, LIMIT)
    record = json.loads(out.getvalue())
    assert result.code == EXIT_INTERRUPTED
    assert record["status"] == "interrupted" and record["is_error"] is True
    assert record["error"] == "stopped (Ctrl+C): the turn is interrupted and the session closed."
    assert record["result"] == "Halfway."

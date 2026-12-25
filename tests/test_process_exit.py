"""How the end of a program abc started is noticed (`process_control`): by several at once, one of them leaving early."""

from __future__ import annotations

import asyncio
import sys
import time

from agent_bridge.process_control import _told_of_exit, _wait_for_leader_exit, spawn_managed_process

WAITS = "import sys; sys.stdin.readline(); sys.exit(7)"


async def test_each_of_several_that_wait_for_a_programs_end_is_told_though_the_first_gave_up() -> None:
    for gives_up in (0, 1, 2):
        proc, managed = await spawn_managed_process(sys.executable, "-c", WAITS, stdin=asyncio.subprocess.PIPE)
        waiting = []
        for _ in range(3):
            waiting.append(asyncio.create_task(_wait_for_leader_exit(proc)))
            await asyncio.sleep(0)
        waiting.pop(gives_up).cancel()
        await asyncio.sleep(0.05)
        assert len(_told_of_exit(proc)) == 2  # who gave up is not kept until the program ends
        proc.stdin.write(b"\n")
        assert await asyncio.wait_for(asyncio.gather(*waiting), 10) == [7, 7]
        assert await _wait_for_leader_exit(proc) == 7  # asked once it is over
        await managed.terminate()


async def test_the_end_is_told_though_a_child_of_the_program_keeps_its_output_open() -> None:
    leaves = ("import subprocess, sys\n"
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
              "sys.exit(3)\n")
    proc, managed = await spawn_managed_process(sys.executable, "-c", leaves)
    began = time.monotonic()
    assert await asyncio.wait_for(_wait_for_leader_exit(proc), 15) == 3
    assert time.monotonic() - began < 10
    assert await managed.terminate()


async def test_waiting_for_a_program_that_runs_does_not_wake_abc_up_all_the_time() -> None:
    proc, managed = await spawn_managed_process(sys.executable, "-c", WAITS, stdin=asyncio.subprocess.PIPE)
    waiting = asyncio.create_task(_wait_for_leader_exit(proc))
    loop, rounds = asyncio.get_running_loop(), 0
    once = loop._run_once  # type: ignore[attr-defined]

    def counted() -> None:
        nonlocal rounds
        rounds += 1
        once()

    await asyncio.sleep(0.2)
    loop._run_once = counted  # type: ignore[attr-defined]
    await asyncio.sleep(1.5)
    loop._run_once = once  # type: ignore[attr-defined]
    assert not waiting.done() and rounds <= 10, rounds
    proc.stdin.write(b"\n")
    assert await asyncio.wait_for(waiting, 10) == 7
    await managed.terminate()

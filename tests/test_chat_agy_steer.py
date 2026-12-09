"""Steering on abc's agy route, and the note with No, played against recordings of agy 1.5.26.

agy takes a second `session/prompt` written while a turn runs as a steer: the running prompt replies at once and
the new prompt's reply ends the work. These tests drive `AgyOrchestrator` through `tests/rpc_standin.py` with the
`steer`, `steer_held` and `steer_race` recordings (and the `AgySession` helper of `test_chat_agy.py`). Where a test
plays a variant, it says how and why.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from test_chat_agy import AgySession, _at, _method, _prompt_steps, _prompt_text, _reply_to, _steps, _update
from test_chat_codex import _activity, _of, until

from agent_bridge.chat.contract import (
    ApprovalRequested,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
)

SESSION = "00000000-0000-4000-8000-000000000001"
REFUSAL = ("Can't add this prompt to session 00000000-0000-4000-8000-000000000001: the running prompt is waiting for "
           "a permission or question answer; answer it or send session/cancel, then send this prompt again")


def _prompts(s: AgySession) -> list[str]:
    return [p["prompt"][0]["text"] for p in s.params("session/prompt")]


def _wire_at(s: AgySession, pred: Any) -> int:
    return next(i for i, (way, msg) in enumerate(s.wire) if pred(way, msg))


async def test_a_steer_goes_in_at_once_and_is_delivered_when_the_running_prompt_replies(tmp_path: Path) -> None:
    """`steer` up to the end of its first turn: a story, steered after its first piece."""
    steps = _steps("steer")
    first, steered = _prompt_steps(steps)[:2]
    s = AgySession(tmp_path, steps[:_reply_to(steps, steered) + 1])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: _activity([e], "message_delta"))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_prompt_text(steps, first), _prompt_text(steps, steered)]
    delivered = events.index(SteerDelivered("m1"))
    before, after = events[:delivered], events[delivered + 1:]
    cut = _activity(before, "message")
    assert len(cut) == 1 and cut[0].text == "Every evening at dusk"  # the text streaming is closed first
    assert _activity(before)[-1] is cut[0]
    pieces, whole = _activity(after, "message_delta"), _activity(after, "message")
    assert len(whole) == 1 and {p.item_id for p in pieces} == {whole[0].item_id} != {cut[0].item_id}
    assert whole[0].text == "".join(p.text for p in pieces) and whole[0].text.endswith("safely steered.")
    recorded = [st for st in steps[_reply_to(steps, first):_reply_to(steps, steered)]
                if _update(st["msg"]).get("sessionUpdate") == "agent_message_chunk"]
    assert len(pieces) == len(recorded) == 29  # the usage reading in the middle of them does not end the text
    assert events[-1].status == "completed" and events[-1].usage["totalTokens"] == 24855  # the first reply had none
    assert not _of(events, SteerReturned)
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_and_stop_together_come_back_stopped_and_the_late_echo_shows_nothing(tmp_path: Path) -> None:
    """`steer` without its first turn (steps 14 to 49): a story, a steer and Stop at once, both cancelled, then
    agy's late echo of the steer's text."""
    steps = _steps("steer")
    first, steered = _prompt_steps(steps)[2:4]
    assert first == 50 and steps[53]["msg"]["method"] == "session/cancel"
    s = AgySession(tmp_path, steps[:14] + steps[50:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: _activity([e], "message_delta"))
    await s.orch.steer("m2", _prompt_text(steps, steered))
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s)[-1] == "Also end it with the word: late."
    assert s.params("session/cancel") == [{"sessionId": SESSION}]
    returned = events.index(SteerReturned("m2", "stopped"))
    assert _activity(events[:returned], "message")[-1].text == "Before dawn"
    assert returned == len(events) - 2 and events[-1].status == "interrupted"
    assert events[-1].usage["totalTokens"] == 12772
    await until(lambda: any(way == "in" and m.get("params", {}).get("update", {}).get("sessionUpdate") ==
                            "user_message_chunk" for way, m in s.wire))  # agy's late echo is read
    assert not await s.until(lambda e: True, timeout=0.3)
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_with_no_turn_comes_back_at_once_and_one_during_stop_comes_back_stopped(tmp_path: Path) -> None:
    """`stop_command` with a pause after abc's cancel (step 22), so that the second steer comes while the Stop is
    on its way."""
    steps = _steps("stop_command")
    cancel = _at(steps, _method("session/cancel"))
    s = AgySession(tmp_path, steps[:cancel + 1] + [{"dir": "sleep", "s": 1.0}] + steps[cancel + 1:])
    await s.ready()
    await s.orch.steer("m0", "nothing runs")
    assert (await s.until(lambda e: isinstance(e, SteerReturned)))[-1] == SteerReturned("m0", "no_turn")
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(got[-1].request_id, "allow")
    await s.orch.interrupt()
    await s.orch.steer("m9", "too late")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events.index(SteerReturned("m9", "stopped")) < len(events) - 1 and events[-1].status == "interrupted"
    assert len(_prompts(s)) == 1
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_during_stop_comes_back_at_once_not_when_agy_replies(tmp_path: Path) -> None:
    """`stop_command` with a two-second pause after abc's cancel (step 22): a steer sent while the Stop is on its way
    comes back stopped at once, well before agy's `cancelled` reply ends the turn."""
    steps = _steps("stop_command")
    cancel = _at(steps, _method("session/cancel"))
    s = AgySession(tmp_path, steps[:cancel + 1] + [{"dir": "sleep", "s": 2.0}] + steps[cancel + 1:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    got = await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.answer(got[-1].request_id, "allow")
    await s.orch.interrupt()
    await s.orch.steer("m9", "too late")
    soon = await s.until(lambda e: isinstance(e, (SteerReturned, TurnEnded)), timeout=0.8)
    assert soon and soon[-1] == SteerReturned("m9", "stopped")
    assert not any(isinstance(e, TurnEnded) for e in soon)
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-1].status == "interrupted" and SteerReturned("m9", "stopped") not in events
    assert len(_prompts(s)) == 1
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_while_an_approval_waits_is_held_until_the_answered_call_moves_on(tmp_path: Path) -> None:
    """`steer_held` up to the end of its first turn."""
    steps = _steps("steer_held")
    first, steered = _prompt_steps(steps)[:2]
    s = AgySession(tmp_path, steps[:_reply_to(steps, steered) + 1])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.steer("m1", _prompt_text(steps, steered))
    assert len(_prompts(s)) == 1  # held: agy refuses a prompt while a request waits
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    answer = _wire_at(s, lambda way, m: way == "out" and m.get("id") == "1")
    moved = next(i for i, (way, m) in enumerate(s.wire) if i > answer and way == "in"
                 and m.get("params", {}).get("update", {}).get("status") == "in_progress"
                 and m["params"]["update"]["toolCallId"] == "call_1")
    written = _wire_at(s, lambda way, m: way == "out" and m.get("method") == "session/prompt" and
                       m["params"]["prompt"][0]["text"] == _prompt_text(steps, steered))
    assert answer < moved < written
    assert events.index(SteerDelivered("m1")) < len(events) - 1 and events[-1].status == "completed"
    assert _activity(events, "message")[-1].text == "The output is `held-6203` steered."
    await s.close()
    assert s.records("mismatch") == []


async def test_the_note_with_no_goes_once_the_refused_call_moves_on_and_shows_when_agy_has_it(tmp_path: Path) -> None:
    """`steer_held` without its first turn (steps 9 to 28): a command refused with a note, then the command the
    note asked for, allowed."""
    steps = _steps("steer_held")
    first, note_at = _prompt_steps(steps)[2:4]
    note = _prompt_text(steps, note_at)
    s = AgySession(tmp_path, steps[:9] + steps[29:])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.answer(request.request_id, "deny", message=f"  {note}  ")
    second = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    assert second.item_id == "call_3"
    await s.orch.answer(second.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    denied = _wire_at(s, lambda way, m: way == "out" and m.get("id") == "2")
    moved = _wire_at(s, lambda way, m: way == "in" and m.get("params", {}).get("update", {}).get("toolCallId") ==
                     "call_2" and m["params"]["update"].get("status") == "in_progress")
    written = _wire_at(s, lambda way, m: way == "out" and m.get("method") == "session/prompt" and
                       m["params"]["prompt"][0]["text"] == note)
    assert s.wire[denied][1]["result"] == {"outcome": {"outcome": "selected", "optionId": "deny"}}
    assert denied < moved < written
    notices = [e.text for e in _activity(s.events, "notice")]
    assert notices == [f"Your note with the refusal: {note}"]
    assert not _of(s.events, SteerDelivered) and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed" and events[-1].usage["totalTokens"] == 11111 + 22842
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_refused_while_a_request_was_on_its_way_is_held_and_written_again(tmp_path: Path) -> None:
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: _activity([e], "command"))
    await s.orch.steer("m1", _prompt_text(steps, steered))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in s.wire if way == "in"))
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    text = _prompt_text(steps, steered)
    assert _prompts(s) == [_prompt_text(steps, first), text, text]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed" and _activity(events, "message")[-1].text.endswith("steered.")
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_refused_three_times_comes_back_failed_with_agys_message(tmp_path: Path) -> None:
    """`steer_race` with two more refusals of the steer after it is written again (after step 24), and without the
    steer's own reply (step 29), which never comes for a prompt agy did not take."""
    steps = _steps("steer_race")
    again = _prompt_steps(steps)[2]
    refusal = steps[_at(steps, lambda m: "error" in m)]
    assert again == 24 and refusal["msg"]["error"]["message"] == REFUSAL
    more: list[dict[str, Any]] = []
    for wire_id in (7, 70):
        error = copy.deepcopy(refusal)
        error["msg"]["id"] = wire_id
        write = copy.deepcopy(steps[again])
        write["msg"]["id"] = wire_id
        more += ([error] if wire_id == 7 else [write, error])
    s = AgySession(tmp_path, steps[:again + 1] + more + steps[again + 1:29])
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.until(lambda e: _activity([e], "command"))
    await s.orch.steer("m1", _prompt_text(steps, again))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in s.wire if way == "in"))
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert len(_prompts(s)) == 4  # the message, then the steer three times
    assert _of(s.events, SteerReturned) == [SteerReturned("m1", "failed", f"agy did not take the message: {REFUSAL}")]
    assert events.index(_of(events, SteerReturned)[0]) < len(events) - 1 and not _of(s.events, SteerDelivered)
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_any_other_error_to_a_steer_comes_back_failed_at_once(tmp_path: Path) -> None:
    """`steer_race` with agy's refusal (step 21) swapped for another error, so abc writes the steer only once: the
    second write (step 24) and the steer's reply (step 29) are cut."""
    steps = _steps("steer_race")
    at = _at(steps, lambda m: "error" in m)
    steps[at]["msg"]["error"] = {"code": -32000, "message": "agy is busy elsewhere"}
    s = AgySession(tmp_path, steps[:24] + steps[25:29])
    await s.ready()
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.until(lambda e: _activity([e], "command"))
    await s.orch.steer("m1", "Also end your reply with the word: steered.")
    got = await s.until(lambda e: isinstance(e, SteerReturned))
    assert got[-1] == SteerReturned("m1", "failed", "agy did not take the message: agy is busy elsewhere")
    request = _of(got, ApprovalRequested)[0]
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert len(_prompts(s)) == 2 and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_steers_still_held_when_the_last_prompt_replies_come_back_no_turn(tmp_path: Path) -> None:
    """`steer_held`'s first turn without the update after the answer and the steer's write (steps 21 and 22), and
    without what followed the prompt's reply: the prompt replies while the call still waits."""
    steps = _steps("steer_held")
    first, steered = _prompt_steps(steps)[:2]
    assert steered == 22
    s = AgySession(tmp_path, steps[:21] + [steps[_reply_to(steps, first)]])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.steer("m1", _prompt_text(steps, steered))
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert events[-2:] == [SteerReturned("m1", "no_turn"), events[-1]] and events[-1].status == "completed"
    assert len(_prompts(s)) == 1
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_held_at_stop_comes_back_stopped(tmp_path: Path) -> None:
    steps = _steps("stop_approval")
    s = AgySession(tmp_path, steps)
    await s.ready(effort="medium")
    await s.orch.send(_prompt_text(steps, _prompt_steps(steps)[0]))
    await s.until(lambda e: isinstance(e, ApprovalRequested))
    await s.orch.steer("m1", "and then some")
    await s.orch.interrupt()
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _of(events, SteerReturned) == [SteerReturned("m1", "stopped")] and events[-1].status == "interrupted"
    assert len(_prompts(s)) == 1
    await s.close()
    assert s.records("mismatch") == []


async def test_a_note_that_cannot_reach_agy_is_one_notice_saying_why(tmp_path: Path) -> None:
    """`tools` up to the end of its second turn, without the refused command's two updates (steps 32 and 33): the
    prompt replies while the call still waits, so the note is never written."""
    steps = _steps("tools")
    first, second = _prompt_steps(steps)[:2]
    assert [steps[i]["msg"]["params"]["update"]["status"] for i in (32, 33)] == ["in_progress", "failed"]
    s = AgySession(tmp_path, steps[:32] + [steps[_reply_to(steps, second)]])
    await s.ready()
    await s.answering(_prompt_text(steps, first), lambda r: ("allow", {}))
    events = await s.answering(_prompt_text(steps, second), lambda r: ("deny", {"message": "use printf instead"}))
    notices = [e.text for e in _activity(events, "notice")]
    assert notices == ["The refusal was sent, but its note did not reach agy: the turn ended first."]
    assert _activity(events)[-1].kind == "notice" and events[-1].status == "completed"
    assert len(_prompts(s)) == 2
    await s.close()
    assert s.records("mismatch") == []


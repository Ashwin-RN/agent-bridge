"""The faster tier on the Codex route (contract rule 17), played over `tests/rpc_standin.py`. No test starts the
real CLI.

No recording holds a `serviceTier` call: what Codex 0.172.0 was seen to do is in the route's docstring (The faster
tier). So every test composes its steps in memory from recorded pieces: `settings_switch`'s start-up (the model list
gives each model one tier, `priority`, "Fast", with "2x speed, increased usage" for gpt-6.2-sol and gpt-6.2-astra and
"1.5x speed" for gpt-6.1-terra; the `thread/start` reply has `serviceTier` null), then the settings update abc writes,
its reply and Codex's `thread/settings/updated` (a recorded one, its `serviceTier` set to what Codex was seen to
send). Each test says what it changes and why. `switch` and `picker` give the sessions opened in the window, and
NVIDIA's `turns` its start-up.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_codex import MARK, THREAD, Session, _marked, _of, _reply_to, _steps, _switching_start
from test_chat_codex_sessions import SAVED, Switch, _is_ready, _open_steps
from test_chat_nvidia import NvSession
from test_chat_nvidia import _steps as _nv_steps

from agent_bridge.chat.codex import (
    FAST_ENDED,
    FAST_LEFT,
    FAST_MODEL_SWITCHING,
    FAST_NONE,
    FAST_OTHER_OFF,
    FAST_OTHER_TIER,
    FAST_REFUSED,
    FAST_UNANSWERED,
)
from agent_bridge.chat.contract import (
    Busy,
    CallFailed,
    Choice,
    Notice,
    SessionEnded,
    SessionReady,
    StateChanged,
    Unsupported,
)
from agent_bridge.chat.nvidia import NO_FAST

SETTINGS = "thread/settings/update"
UPDATED = "thread/settings/updated"
SOL, ASTRA, TERRA = "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"
FAST = Choice("priority", "Fast", "2x speed, increased usage")


def _recorded() -> list[dict[str, Any]]:
    return _steps("settings_switch")


def _notified(tier: str | None, thread: str = THREAD, **settings: Any) -> dict[str, Any]:
    """A recorded `thread/settings/updated` of `settings_switch` with `serviceTier` set to `tier` (Codex sent
    "priority" once it was on and "default" once it was off) and any other setting given."""
    note = copy.deepcopy(next(st for st in _recorded() if st["dir"] == "in" and st["msg"].get("method") == UPDATED))
    note["msg"]["params"]["threadId"] = thread
    note["msg"]["params"]["threadSettings"].update(serviceTier=tier, **settings)
    return note


def _call(wire_id: int) -> dict[str, Any]:
    """A settings update abc writes; the stand-in matches it by method, so its params are checked from the log."""
    return {"dir": "out", "msg": {"id": wire_id, "method": SETTINGS, "params": {}}}


def _ok(wire_id: int) -> dict[str, Any]:
    return {"dir": "in", "msg": {"id": wire_id, "result": {}}}


def _refused(wire_id: int, message: str) -> dict[str, Any]:
    """An error reply: none was ever recorded (Codex took every tier it was sent), so its shape is Codex's usual."""
    return {"dir": "in", "msg": {"id": wire_id, "error": {"code": -32600, "message": message}}}


def _start(tiers: list[dict[str, str]] | None = None, *, on: bool = False) -> list[dict[str, Any]]:
    """`settings_switch`'s start-up, with gpt-6.2-sol (the model in force) listing `tiers` when given, and with the
    `thread/start` reply's `serviceTier` "priority" when `on` (a thread Codex runs on that tier)."""
    steps = _switching_start(_recorded())
    if tiers is not None:
        models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
        next(m for m in models if m["id"] == SOL)["serviceTiers"] = tiers
    if on:
        steps[_reply_to(steps, "thread/start")]["msg"]["result"]["serviceTier"] = "priority"
    return steps


def _fast(events: list[Any]) -> list[Any]:
    return [e for e in events if isinstance(e, StateChanged) and e.fast is not None]


# --- what is offered ------------------------------------------------------------------------------------------------


async def test_the_tier_offered_is_the_one_the_model_in_force_lists_in_codexs_words(tmp_path: Path) -> None:
    s = Session(tmp_path, _start())
    ready = await s.ready()
    assert ready.model == SOL and ready.capabilities.fast == FAST
    assert ready.fast is False  # the reply's serviceTier null
    await s.close()


async def test_a_model_that_lists_no_tier_offers_none_and_set_fast_writes_nothing(tmp_path: Path) -> None:
    """Composed: gpt-6.2-sol lists no tier (Codex's model list may give a model none)."""
    s = Session(tmp_path, _start([]))
    ready = await s.ready()
    assert ready.capabilities.fast is None
    with pytest.raises(Unsupported) as refused:
        await s.orch.set_fast(True)
    assert str(refused.value) == FAST_NONE.format(model=SOL)
    await s.close()
    assert s.params(SETTINGS) == []


async def test_a_model_that_lists_two_tiers_offers_the_first_and_set_fast_writes_its_id(tmp_path: Path) -> None:
    """Composed: gpt-6.2-sol lists two tiers, a made-up one first (Codex's list may give more than one)."""
    flex = {"id": "flex", "name": "Flex", "description": "slower, less usage"}
    s = Session(tmp_path, _start([flex, {"id": "priority", "name": "Fast", "description": "2x speed"}])
                + [_call(801), _ok(801), _notified("flex"), MARK])
    ready = await s.ready()
    assert ready.capabilities.fast == Choice("flex", "Flex", "slower, less usage")
    await s.orch.set_fast(True)
    await s.until(_marked)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "serviceTier": "flex"}]
    await s.close()


async def test_a_model_switch_that_changes_the_tier_offered_sends_session_ready_after_its_state_changed(
        tmp_path: Path) -> None:
    """Composed: a switch to gpt-6.1-terra, whose tier says "1.5x speed", answered `{}` and notified."""
    s = Session(tmp_path, _start() + [_call(801), _ok(801), _notified(None, model=TERRA), MARK])
    await s.ready()
    await s.orch.set_model(TERRA)
    got = await s.until(_marked)
    changed = next(i for i, e in enumerate(got) if isinstance(e, StateChanged) and e.model == TERRA)
    again = [i for i, e in enumerate(got) if isinstance(e, SessionReady)]
    assert len(again) == 1 and again[0] > changed
    assert got[again[0]].capabilities.fast == Choice("priority", "Fast", "1.5x speed")
    assert got[again[0]].model == TERRA and got[again[0]].fast is False
    await s.close()


async def test_a_model_switch_that_offers_the_same_tier_sends_no_session_ready(tmp_path: Path) -> None:
    """Composed: a switch to gpt-6.2-astra, whose tier is gpt-6.2-sol's, answered `{}` and notified."""
    s = Session(tmp_path, _start() + [_call(801), _ok(801), _notified(None, model=ASTRA), MARK])
    await s.ready()
    await s.orch.set_model(ASTRA)
    got = await s.until(_marked)
    assert StateChanged(model=ASTRA) in got and not _of(got, SessionReady)
    await s.close()


# --- on and off -----------------------------------------------------------------------------------------------------


async def test_on_writes_the_tier_alone_with_the_listed_id_and_its_reply_is_the_outcome(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_call(801), _ok(801)])
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(fast=True)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "serviceTier": "priority"}]
    await s.close()


async def test_off_writes_default_alone_and_its_reply_is_the_outcome(tmp_path: Path) -> None:
    """Composed: a thread that runs on the tier (its reply says "priority")."""
    s = Session(tmp_path, _start(on=True) + [_call(801), _ok(801)])
    ready = await s.ready()
    assert ready.fast is True
    await s.orch.set_fast(False)
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)))
    assert got[-1] == StateChanged(fast=False)
    assert s.params(SETTINGS) == [{"threadId": THREAD, "serviceTier": "default"}]
    await s.close()


async def test_a_call_that_changes_nothing_still_ends_in_its_state_changed(tmp_path: Path) -> None:
    """Composed: off while it is off, answered `{}` with no notification, as Codex was seen to do."""
    s = Session(tmp_path, _start() + [_call(801), _ok(801), MARK])
    await s.ready()
    await s.orch.set_fast(False)
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=False)]
    await s.close()


async def test_an_error_reply_is_one_call_failed_with_codexs_message(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_call(801), _refused(801, "not on this plan"), MARK])
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(_marked)
    assert _of(got, CallFailed) == [CallFailed("set_fast", FAST_REFUSED.format(state="on",
                                                                               message="not on this plan"))]
    assert not _fast(got)
    await s.close()


async def test_a_call_never_answered_is_given_up_on_within_the_bound(tmp_path: Path) -> None:
    """Composed: the update is read and never answered (the stand-in answers nothing)."""
    s = Session(tmp_path, _start() + [_call(801)], hold_seconds=0.5)
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(lambda e: isinstance(e, (StateChanged, CallFailed)), timeout=10)
    assert got and got[-1] == CallFailed("set_fast", FAST_UNANSWERED.format(seconds=0.5))
    rest = await s.close()
    assert not _of(rest, CallFailed)  # one outcome only


async def test_a_call_unanswered_at_close_ends_in_its_call_failed_before_session_ended(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_call(801)])
    await s.ready()
    await s.orch.set_fast(True)
    rest = await s.close()
    ends = [e for e in rest if isinstance(e, (CallFailed, SessionEnded))]
    assert ends[:-1] == [CallFailed("set_fast", FAST_ENDED.format(state="on"))] and isinstance(ends[-1], SessionEnded)


async def test_on_while_a_model_switch_is_unanswered_is_refused_and_off_is_still_written(tmp_path: Path) -> None:
    """Composed: a model switch Codex has read and not answered (the stand-in answers nothing to the first update).
    The tier on would be the one of the model being left."""
    s = Session(tmp_path, _start() + [_call(801), _call(802), _ok(802)])
    await s.ready()
    await s.orch.set_model(TERRA)
    with pytest.raises(Busy) as refused:
        await s.orch.set_fast(True)
    assert str(refused.value) == FAST_MODEL_SWITCHING
    assert [p for p in s.params(SETTINGS) if "serviceTier" in p] == []
    await s.orch.set_fast(False)
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.fast is not None)
    assert got[-1] == StateChanged(fast=False)
    assert [p for p in s.params(SETTINGS) if "serviceTier" in p] == [{"threadId": THREAD, "serviceTier": "default"}]
    await s.close()


async def test_a_tier_notified_while_a_call_goes_unanswered_is_reported_after_its_call_failed(tmp_path: Path) -> None:
    """Composed: the update is read, Codex notifies the tier in force and the reply never comes. The tier is on at
    Codex, so the screen must say so."""
    s = Session(tmp_path, _start() + [_call(801), _notified("priority")], hold_seconds=0.5)
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.fast is not None, timeout=10)
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [
        CallFailed("set_fast", FAST_UNANSWERED.format(seconds=0.5)), StateChanged(fast=True)]
    rest = await s.close()
    assert not _fast(rest) and not _of(rest, CallFailed)


async def test_a_call_given_up_on_with_nothing_notified_changes_nothing_more(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_call(801), MARK], hold_seconds=0.5)
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(lambda e: isinstance(e, CallFailed), timeout=10)
    assert not _fast(got)
    rest = await s.close()
    assert not _fast(rest)


# --- the notification -----------------------------------------------------------------------------------------------


async def test_a_tier_codex_reports_by_itself_is_one_state_changed_each_time_it_changes(tmp_path: Path) -> None:
    """Composed: Codex's notification with no call open, saying the tier is on, on again, then off."""
    s = Session(tmp_path, _start() + [_notified("priority"), _notified("priority"), _notified("default"), MARK])
    await s.ready()
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=True), StateChanged(fast=False)]
    await s.close()


async def test_a_reply_and_a_notification_that_agree_give_one_state_changed(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_call(801), _ok(801), _notified("priority"), MARK])
    await s.ready()
    await s.orch.set_fast(True)
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=True)]
    await s.close()


async def test_a_mode_and_an_effort_switch_beside_it_each_write_their_own_field(tmp_path: Path) -> None:
    """Composed: a switch to ask, then fast on, then effort low, written before any reply; each answered `{}` in turn
    and notified, the notification of the mode switch still carrying the tier off."""
    s = Session(tmp_path, _start() + [_call(801), _call(802), _call(803),
                                      _ok(801), _notified(None, approvalPolicy="on-request"),
                                      _ok(802), _notified("priority", approvalPolicy="on-request"),
                                      _ok(803), _notified("priority", approvalPolicy="on-request", effort="low"),
                                      MARK])
    await s.ready()
    await s.orch.set_mode("ask")
    await s.orch.set_fast(True)
    await s.orch.set_effort("low")
    got = await s.until(_marked)
    assert s.params(SETTINGS) == [
        {"threadId": THREAD, "approvalPolicy": "on-request", "sandboxPolicy": {"type": "workspaceWrite"}},
        {"threadId": THREAD, "serviceTier": "priority"},
        {"threadId": THREAD, "effort": "low"}]
    assert [e for e in got if isinstance(e, StateChanged)] == [
        StateChanged(mode="ask"), StateChanged(fast=True), StateChanged(effort="low")]
    await s.close()


async def test_fast_left_on_after_a_switch_to_a_model_with_no_tier_is_shown_and_can_still_be_turned_off(
        tmp_path: Path) -> None:
    """Composed: a thread on the tier, then a switch to a model the list does not have, notified with the tier still
    on, as the notification reports the tier in force. Nothing is sent by itself; on is refused (no tier to name),
    and off is still written, with Codex's own word for no tier: a tier left on uses more of the quota."""
    s = Session(tmp_path, _start(on=True) + [_call(801), _ok(801), _notified("priority", model="my-own-model"), MARK,
                                             _call(802), _ok(802)])
    await s.ready()
    await s.orch.set_model("my-own-model")
    got = await s.until(_marked)
    again = _of(got, SessionReady)
    assert len(again) == 1 and again[0].capabilities.fast is None and again[0].fast is True
    assert not _fast(got)
    assert [p for p in s.params(SETTINGS) if "serviceTier" in p] == []
    with pytest.raises(Unsupported):
        await s.orch.set_fast(True)
    await s.orch.set_fast(False)
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.fast is not None)
    assert got[-1] == StateChanged(fast=False)
    assert [p for p in s.params(SETTINGS) if "serviceTier" in p] == [{"threadId": THREAD, "serviceTier": "default"}]
    with pytest.raises(Unsupported):
        await s.orch.set_fast(False)  # off now, and nothing listed: there is no tier here
    await s.close()


# --- sessions in the window -----------------------------------------------------------------------------------------


async def test_clear_starts_from_the_fresh_threads_reply_and_carries_nothing_over(tmp_path: Path) -> None:
    """Composed: `switch`, the fresh thread's `thread/start` reply saying "priority" (the first thread's says null, and
    its recorded turn's notification says null too)."""
    sw = Switch()
    sw.fresh[_reply_to(sw.fresh, "thread/start")]["msg"]["result"]["serviceTier"] = "priority"
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe)
    first = await s.ready()
    assert first.fast is False
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, SessionReady) and e.session_id != first.session_id)
    assert got[-1].fast is True and not _fast(got)
    await s.close()
    assert s.params(SETTINGS) == []


async def test_resume_starts_from_the_opened_threads_reply(tmp_path: Path) -> None:
    """Composed: `picker` with the reopened session's `thread/resume` reply saying "priority"."""
    steps = _open_steps(tmp_path)
    at = next(i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "thread/resume")
    reply = next(st for st in steps[at:] if st["dir"] == "in" and st["msg"].get("id") == steps[at]["msg"]["id"]
                 and "method" not in st["msg"])
    reply["msg"]["result"]["serviceTier"] = "priority"
    s = Session(tmp_path, steps)
    first = await s.ready()
    assert first.fast is False
    await s.orch.open_session(SAVED)
    got = await s.until(_is_ready(SAVED))
    assert got[-1].fast is True and not _fast(got)
    await s.close()


async def test_a_call_unanswered_when_the_window_switches_ends_after_the_new_session_ready(tmp_path: Path) -> None:
    """Composed: `switch`, fast on written and never answered, then a fresh session."""
    sw = Switch()
    s = Session(tmp_path, sw.start + [_call(801)] + sw.fresh + sw.unsubscribe)
    first = await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.set_fast(True)
    await s.orch.new_session()
    got = await s.until(lambda e: isinstance(e, CallFailed) and e.call == "set_fast")
    ready_at = next(i for i, e in enumerate(got) if isinstance(e, SessionReady) and e.session_id != first.session_id)
    assert got[-1] == CallFailed("set_fast", FAST_LEFT.format(state="on")) and ready_at < len(got) - 1
    rest = await s.close()
    assert not _of(rest, CallFailed)


# --- a tier of Codex's that is not the one offered ------------------------------------------------------------------


def _on_flex() -> list[dict[str, Any]]:
    """Composed: `settings_switch`'s start-up with the `thread/start` reply on `flex`, the slower tier Codex's
    config reference names (`service_tier = "flex"`); the model in force lists `priority` alone."""
    steps = _start()
    steps[_reply_to(steps, "thread/start")]["msg"]["result"]["serviceTier"] = "flex"
    return steps


async def test_a_thread_on_another_tier_than_the_one_offered_is_not_fast_and_is_named_once(tmp_path: Path) -> None:
    """Any tier but the default counted as the faster one: a thread on `flex` read "Fast · 2x speed"."""
    s = Session(tmp_path, _on_flex() + [_notified("flex"), _notified("flex"), MARK])
    ready = await s.ready()
    assert ready.capabilities.fast == FAST and ready.fast is False
    got = await s.until(_marked)
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="flex", label="Fast"))]  # once, after ready
    assert not _fast(got)
    await s.close()


async def test_a_thread_started_on_another_tier_is_named_with_no_notification_of_it(tmp_path: Path) -> None:
    s = Session(tmp_path, _on_flex() + [MARK])
    assert (await s.ready()).fast is False
    got = await s.until(_marked)
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="flex", label="Fast"))]
    await s.close()


async def test_a_notification_of_another_tier_alone_is_named_and_is_not_fast(tmp_path: Path) -> None:
    s = Session(tmp_path, _start() + [_notified("flex"), MARK])
    await s.ready()
    got = await s.until(_marked)
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="flex", label="Fast"))] and not _fast(got)
    await s.close()


async def test_off_leaves_another_tier_of_codexs_as_it_is_and_on_replaces_it(tmp_path: Path) -> None:
    s = Session(tmp_path, _on_flex() + [_call(801), _ok(801), _notified("priority"), MARK])
    await s.ready()
    with pytest.raises(Unsupported) as refused:
        await s.orch.set_fast(False)
    assert str(refused.value) == FAST_OTHER_OFF.format(tier="flex")
    await s.orch.set_fast(True)
    got = await s.until(_marked)
    assert _fast(got) == [StateChanged(fast=True)]
    assert s.params(SETTINGS) == [{"threadId": THREAD, "serviceTier": "priority"}]  # off wrote nothing
    await s.close()


async def test_a_tier_left_on_that_the_new_model_does_not_offer_is_not_fast_there_and_is_named(tmp_path: Path) -> None:
    """Composed: fast on, then a switch to gpt-6.1-terra made to list a tier of its own (`turbo`, made up). The
    thread is still on `priority`: shown as the new model's tier it would be wrong, and `/fast on` writes `turbo`."""
    steps = _start(on=True)
    models = steps[_reply_to(steps, "model/list")]["msg"]["result"]["data"]
    terra = next(m for m in models if m["id"] == TERRA)
    terra["serviceTiers"] = [{"id": "turbo", "name": "Turbo", "description": "3x"}]
    s = Session(tmp_path, steps + [_call(801), _ok(801), _notified("priority", model=TERRA), MARK])
    ready = await s.ready()
    assert ready.fast is True
    await s.orch.set_model(TERRA)
    got = await s.until(_marked)
    again = _of(got, SessionReady)
    assert len(again) == 1 and again[0].capabilities.fast == Choice("turbo", "Turbo", "3x") and again[0].fast is False
    assert _of(got, Notice) == [Notice(FAST_OTHER_TIER.format(tier="priority", label="Turbo"))]
    await s.close()


# --- two calls, and a call during a switch of session ---------------------------------------------------------------


async def test_with_two_calls_unanswered_the_tier_notified_is_reported_after_the_last_gives_up(tmp_path: Path) -> None:
    """Composed: two updates written, the tier notified, neither answered. The tier in force is said once every
    call has had its outcome, not between them."""
    s = Session(tmp_path, _start() + [_call(801), _call(802), _notified("priority")], hold_seconds=0.5)
    await s.ready()
    await s.orch.set_fast(True)
    await s.orch.set_fast(True)
    got = await s.until(lambda e: isinstance(e, StateChanged) and e.fast is not None, timeout=10)
    failed = CallFailed("set_fast", FAST_UNANSWERED.format(seconds=0.5))
    assert [e for e in got if isinstance(e, (StateChanged, CallFailed))] == [failed, failed, StateChanged(fast=True)]
    await s.close()


async def test_set_fast_is_refused_while_the_window_switches_sessions(tmp_path: Path) -> None:
    sw = Switch()
    s = Session(tmp_path, sw.start + sw.fresh + sw.unsubscribe)
    first = await s.ready()
    await s.turn("Reply with the single word alpha.")
    await s.orch.new_session()
    with pytest.raises(Busy):
        await s.orch.set_fast(True)
    await s.until(lambda e: isinstance(e, SessionReady) and e.session_id != first.session_id)
    await s.close()
    assert s.params(SETTINGS) == []


# --- NVIDIA ---------------------------------------------------------------------------------------------------------


async def test_nvidia_offers_no_tier_reports_none_and_refuses(tmp_path: Path) -> None:
    """Composed: NVIDIA's `turns` start-up, then a `thread/settings/updated` saying "priority" (made up: NVIDIA's
    endpoint has none) that must not be read as a tier."""
    steps = _nv_steps("turns")
    first_turn = next(i for i, st in enumerate(steps) if st["dir"] == "out" and st["msg"].get("method") == "turn/start")
    note = copy.deepcopy(next(st for st in steps if st["dir"] == "in" and st["msg"].get("method") == UPDATED))
    note["msg"]["params"]["threadSettings"]["serviceTier"] = "priority"
    s = NvSession(tmp_path, steps[:first_turn] + [note])
    ready = await s.ready()
    assert ready.capabilities.fast is None and ready.fast is None
    with pytest.raises(Unsupported) as refused:
        await s.orch.set_fast(True)
    assert str(refused.value) == NO_FAST
    got = await s.until(lambda e: False, timeout=0.5)
    assert not _fast(got)
    await s.close()
    assert s.params(SETTINGS) == []

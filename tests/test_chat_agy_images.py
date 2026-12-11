"""Images on abc's agy route, played against recordings of agy 1.5.27.

`images` is one session: a message with an image, a message of an image alone, then a message steered with a message
that has an image. `images_load` is that session reopened in a second process. Their start-up set model
`claude-sonnet-5-5` and then level `low`, so a test that plays `images` starts the session that way; the second
process set nothing, so a test that plays `images_load` asks for nothing. The older recordings (`steer_held`,
`steer_race`) play the held and refused steers: their `initialize` offers images too. The stand-in matches what abc
writes by method only, so every prompt is checked from what it logged. Where a test plays a variant, it says how and
why. The screen has no way to attach an image yet, so no test drives one through it.
"""

from __future__ import annotations

import base64
import copy
from pathlib import Path
from typing import Any

import pytest
from test_chat_agy import AgySession, _prompt_steps, _prompt_text, _reply_to, _steps, _update
from test_chat_codex import _activity, _of, until

from agent_bridge.chat.agy import NO_IMAGES
from agent_bridge.chat.contract import (
    ApprovalRequested,
    ImageAttachment,
    OrchestratorError,
    SessionHistory,
    SessionReady,
    SteerDelivered,
    SteerReturned,
    TurnEnded,
    TurnStarted,
    Unsupported,
    UserMessage,
)

SESSION = "00000000-0000-4000-8000-000000000001"
SONNET = {"model": "claude-sonnet-5-5", "effort": "low"}
START_STEPS = 9  # `images` up to the reply that sets the level: the start-up
FIRST, ALONE, COUNT, STEERED = 9, 19, 35, 37  # `images`: the prompts written, as recorded


def _recorded(steps: list[dict[str, Any]], out: int) -> dict[str, Any]:
    return steps[out]["msg"]["params"]


def _image(steps: list[dict[str, Any]], out: int, nth: int = 0) -> ImageAttachment:
    """The image of a recorded prompt, as bytes held in memory."""
    block = [b for b in _recorded(steps, out)["prompt"] if b["type"] == "image"][nth]
    return ImageAttachment(data=base64.b64decode(block["data"]), media_type=block["mimeType"])


def _text(steps: list[dict[str, Any]], out: int) -> str:
    blocks = [b["text"] for b in _recorded(steps, out)["prompt"] if b["type"] == "text"]
    return blocks[0] if blocks else ""


def _prompts(s: AgySession) -> list[list[dict[str, Any]]]:
    return [p["prompt"] for p in s.params("session/prompt")]


def _offer(steps: list[dict[str, Any]], image: Any) -> list[dict[str, Any]]:
    """A copy of `steps` whose `initialize` reply offers `image` as `promptCapabilities.image` (absent for ...)."""
    steps = copy.deepcopy(steps)
    caps = steps[1]["msg"]["result"]["agentCapabilities"]
    if image is ...:
        del caps["promptCapabilities"]["image"]
    else:
        caps["promptCapabilities"]["image"] = image
    return steps


def _chunks(steps: list[dict[str, Any]], start: int, end: int) -> str:
    return "".join(_update(st["msg"])["content"]["text"] for st in steps[start:end]
                   if st["dir"] == "in" and _update(st["msg"]).get("sessionUpdate") == "agent_message_chunk")


def _usage(steps: list[dict[str, Any]], *replies: int) -> dict[str, int]:
    total: dict[str, int] = {}
    for at in replies:
        for key, value in (steps[at]["msg"]["result"].get("usage") or {}).items():
            total[key] = total.get(key, 0) + value
    return total


# --- the offer ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("offered", "images"), [(True, True), (False, False), (..., False)],
                         ids=["true", "false", "absent"])
async def test_images_are_what_agys_initialize_reply_offers(tmp_path: Path, offered: Any, images: bool) -> None:
    """`images`' start-up, its `initialize` reply offering `promptCapabilities.image` true, false or not at all."""
    s = AgySession(tmp_path, _offer(_steps("images")[:START_STEPS], offered))
    ready = await s.ready(**SONNET)
    assert ready.capabilities.images is images
    await s.close()
    assert s.records("mismatch") == []


async def test_without_the_offer_an_image_raises_unsupported_and_nothing_is_written(tmp_path: Path) -> None:
    """`images`' first turn, its `initialize` reply offering no images: the message then goes without its image."""
    steps = _offer(_steps("images")[:_reply_to(_steps("images"), FIRST) + 1], False)
    s = AgySession(tmp_path, steps)
    await s.ready(**SONNET)
    image = _image(steps, FIRST)
    with pytest.raises(Unsupported) as sent:
        await s.orch.send(_text(steps, FIRST), [image])
    with pytest.raises(Unsupported) as steered:
        await s.orch.steer("m1", "look", [image])
    assert str(sent.value) == str(steered.value) == NO_IMAGES
    assert NO_IMAGES == "This agy does not take images, so this message cannot carry one. Send it without the image."
    assert not await s.until(lambda e: True, timeout=0.3) and _prompts(s) == []
    events = await s.turn(_text(steps, FIRST))  # the message alone goes
    assert events[-1].status == "completed" and _prompts(s) == [[{"type": "text", "text": _text(steps, FIRST)}]]
    await s.close()
    assert s.records("mismatch") == []


# --- what is written ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("held", ["data", "path"])
async def test_a_message_with_an_image_is_its_text_then_the_image_block(tmp_path: Path, held: str) -> None:
    """`images`' first turn, its image given as bytes held in memory or as a file."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:_reply_to(steps, FIRST) + 1])
    await s.ready(**SONNET)
    image = _image(steps, FIRST)
    if held == "path":
        path = tmp_path / "pictures" / "red.png"
        path.parent.mkdir()
        path.write_bytes(image.data or b"")
        image = ImageAttachment(path=str(path), media_type="image/png")
    events = await s.turn(_text(steps, FIRST), attachments=[image])
    assert s.params("session/prompt") == [{**_recorded(steps, FIRST), "sessionId": SESSION}]
    assert [b["type"] for b in _prompts(s)[0]] == ["text", "image"]
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_message_of_an_image_alone_is_the_image_block_alone(tmp_path: Path) -> None:
    """`images` without its first turn (steps 9 to 18)."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:FIRST] + steps[ALONE:COUNT])
    await s.ready(**SONNET)
    events = await s.turn("", attachments=[_image(steps, ALONE)])
    assert _prompts(s) == [_recorded(steps, ALONE)["prompt"]]
    assert [b["type"] for b in _prompts(s)[0]] == ["image"]
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_two_images_go_after_the_text_in_the_order_given(tmp_path: Path) -> None:
    """`images`' first turn sent with two of the recording's images: no recording has a message with two. agy's
    answer is the recorded one, which the stand-in plays whatever the prompt holds."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:_reply_to(steps, FIRST) + 1])
    await s.ready(**SONNET)
    one, two = _image(steps, STEERED), _image(steps, FIRST)
    await s.turn("Which colours?", attachments=[one, two])
    assert _prompts(s) == [[
        {"type": "text", "text": "Which colours?"},
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(one.data or b"").decode("ascii")},
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(two.data or b"").decode("ascii")},
    ]]
    await s.close()
    assert s.records("mismatch") == []


@pytest.mark.parametrize("which", ["missing file", "no path or data"])
async def test_an_image_that_cannot_be_read_raises_before_the_turn_opens_and_nothing_is_written(
        tmp_path: Path, which: str) -> None:
    """`images`' first turn: the message is first sent with an image that cannot be read, then as recorded."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:_reply_to(steps, FIRST) + 1])
    await s.ready(**SONNET)
    missing = tmp_path / "pictures" / "gone.png"
    bad = ImageAttachment(path=str(missing)) if which == "missing file" else ImageAttachment()
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.send(_text(steps, FIRST), [_image(steps, FIRST), bad])
    assert type(raised.value) is OrchestratorError and "\n" not in str(raised.value)
    if which == "missing file":
        assert str(raised.value).startswith(f"Could not read the image {missing}: ")
    else:
        assert str(raised.value) == "An image attachment needs a path or data."
    assert not _of(await s.until(lambda e: True, timeout=0.3), TurnStarted) and _prompts(s) == []
    events = await s.turn(_text(steps, FIRST), attachments=[_image(steps, FIRST)])
    assert isinstance(events[0], TurnStarted) and events[0].turn_id == "t1" and events[-1].status == "completed"
    assert _prompts(s) == [_recorded(steps, FIRST)["prompt"]]
    await s.close()
    assert s.records("mismatch") == []


# --- steering -----------------------------------------------------------------------------------------------------


async def test_a_steer_with_an_image_writes_its_text_then_its_image(tmp_path: Path) -> None:
    """`images` without its first two turns (steps 9 to 34): counting, steered with a question about an image."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:FIRST] + steps[COUNT:])
    await s.ready(**SONNET)
    await s.orch.send(_text(steps, COUNT))
    await s.until(lambda e: _activity([e], "message_delta"))
    await s.orch.steer("m1", _text(steps, STEERED), [_image(steps, STEERED)])
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_recorded(steps, COUNT)["prompt"], _recorded(steps, STEERED)["prompt"]]
    assert _of(events, SteerDelivered) == [SteerDelivered("m1")] and not _of(events, SteerReturned)
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_with_an_image_that_cannot_be_read_raises_and_nothing_of_it_is_kept(tmp_path: Path) -> None:
    """`images` without its first two turns (steps 9 to 34): a steer with a file that is not there, then the
    recorded steer."""
    steps = _steps("images")
    s = AgySession(tmp_path, steps[:FIRST] + steps[COUNT:])
    await s.ready(**SONNET)
    await s.orch.send(_text(steps, COUNT))
    await s.until(lambda e: _activity([e], "message_delta"))
    missing = tmp_path / "pictures" / "gone.png"
    with pytest.raises(OrchestratorError) as raised:
        await s.orch.steer("m0", "and this", [ImageAttachment(path=str(missing))])
    assert type(raised.value) is OrchestratorError
    assert str(raised.value).startswith(f"Could not read the image {missing}: ")
    await s.orch.steer("m1", _text(steps, STEERED), [_image(steps, STEERED)])
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_recorded(steps, COUNT)["prompt"], _recorded(steps, STEERED)["prompt"]]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and not _of(s.events, SteerReturned)
    assert events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_steer_held_while_an_approval_waits_keeps_its_image_when_it_is_written(tmp_path: Path) -> None:
    """`steer_held` up to the end of its first turn, the steer given an image of `images`."""
    steps = _steps("steer_held")
    first, steered = _prompt_steps(steps)[:2]
    image = _image(_steps("images"), FIRST)
    s = AgySession(tmp_path, steps[:_reply_to(steps, steered) + 1])
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await s.orch.steer("m1", _prompt_text(steps, steered), [image])
    assert len(_prompts(s)) == 1  # held
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s)[1] == [
        {"type": "text", "text": _prompt_text(steps, steered)},
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(image.data or b"").decode("ascii")},
    ]
    assert len(_prompts(s)) == 2 and SteerDelivered("m1") in events and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


async def test_a_refused_steer_written_again_keeps_its_image_once(tmp_path: Path) -> None:
    """`steer_race`, the steer given an image of `images`: agy refuses it while its permission request is on its
    way, and abc writes it again."""
    steps = _steps("steer_race")
    first, steered = _prompt_steps(steps)[:2]
    image = _image(_steps("images"), FIRST)
    s = AgySession(tmp_path, steps)
    await s.ready()
    await s.orch.send(_prompt_text(steps, first))
    await s.until(lambda e: _activity([e], "command"))
    await s.orch.steer("m1", _prompt_text(steps, steered), [image])
    request = (await s.until(lambda e: isinstance(e, ApprovalRequested)))[-1]
    await until(lambda: any("error" in m for way, m in s.wire if way == "in"))
    await s.orch.answer(request.request_id, "allow")
    events = await s.until(lambda e: isinstance(e, TurnEnded))
    blocks = [
        {"type": "text", "text": _prompt_text(steps, steered)},
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(image.data or b"").decode("ascii")},
    ]
    assert _prompts(s) == [[{"type": "text", "text": _prompt_text(steps, first)}], blocks, blocks]
    assert _of(s.events, SteerDelivered) == [SteerDelivered("m1")] and events[-1].status == "completed"
    await s.close()
    assert s.records("mismatch") == []


# --- the recording as a whole -------------------------------------------------------------------------------------


async def test_the_recordings_turns_show_agys_answers_and_end_completed_with_their_usage(tmp_path: Path) -> None:
    """The whole of `images`: each turn's prompts as recorded, agy's answer, and the usage of its replies summed."""
    steps = _steps("images")
    first, alone, count, steered = _prompt_steps(steps)
    assert (first, alone, count, steered) == (FIRST, ALONE, COUNT, STEERED)
    s = AgySession(tmp_path, steps)
    await s.ready(**SONNET)
    assert s.options_written() == [("model", "claude-sonnet-5-5"), ("thought_level", "low")]
    one = await s.turn(_text(steps, FIRST), attachments=[_image(steps, FIRST)])
    two = await s.turn("", attachments=[_image(steps, ALONE)])
    await s.orch.send(_text(steps, COUNT))
    await s.until(lambda e: _activity([e], "message_delta"))
    await s.orch.steer("m1", _text(steps, STEERED), [_image(steps, STEERED)])
    three = await s.until(lambda e: isinstance(e, TurnEnded))
    assert _prompts(s) == [_recorded(steps, at)["prompt"] for at in (FIRST, ALONE, COUNT, STEERED)]
    assert [m.text for m in _activity(one, "message")] == ["Red"]
    assert [m.text for m in _activity(two, "message")] == [_chunks(steps, ALONE, _reply_to(steps, ALONE))]
    assert _activity(two, "message")[0].text.startswith("Your message had no text, only a new image.")
    said = [m.text for m in _activity(three, "message")]
    assert "".join(said) == _chunks(steps, COUNT, len(steps)) and said[-1].endswith("\n\nGreen")
    assert three.index(SteerDelivered("m1")) < len(three) - 1
    assert one[-1].status == two[-1].status == three[-1].status == "completed"
    assert one[-1].usage == _usage(steps, _reply_to(steps, FIRST))
    assert two[-1].usage == _usage(steps, _reply_to(steps, ALONE))
    assert three[-1].usage == _usage(steps, _reply_to(steps, COUNT), _reply_to(steps, STEERED))
    assert three[-1].usage["totalTokens"] == 31197  # the first prompt's reply had no usage
    await s.close()
    assert s.records("mismatch") == []


async def test_a_reopened_session_shows_the_text_agy_replays_and_no_image(tmp_path: Path) -> None:
    """`images_load`: agy replays a message of text and an image as its text, and a message of an image alone not at
    all, its answer joined to the answer before it. The list abc writes beside the load to learn the session's folder
    is not in the recording and is left unanswered: this test reads only the history."""
    steps = _steps("images_load")
    s = AgySession(tmp_path, steps)
    await s.start(resume=SESSION, model=None, effort=None)
    got = await s.until(lambda e: isinstance(e, SessionHistory))
    assert [type(e) for e in got] == [SessionReady, SessionHistory] and got[0].history_follows
    history = got[-1]
    users = [[e.text for e in t.entries if isinstance(e, UserMessage)] for t in history.turns]
    said = [[e.text for e in t.entries if not isinstance(e, UserMessage) and e.kind == "message"]
            for t in history.turns]
    images = _steps("images")
    assert users == [[_text(images, FIRST)], [_text(images, COUNT)], [_text(images, STEERED)]]
    assert said[0] == ["Red\n\nYour message had no text, only a new image. The square in this one is blue.\n\nIf you "
                       "meant to ask something else about it, tell me what."]
    assert said[2] == ["Green"]
    assert all(e.kind == "message" for t in history.turns for e in t.entries if not isinstance(e, UserMessage))
    assert [t.status for t in history.turns] == ["completed"] * 3
    await s.close()
    assert s.records("mismatch") == []

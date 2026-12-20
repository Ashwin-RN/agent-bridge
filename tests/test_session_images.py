"""Images in the conversation behind abc's window (`session.py`): what a paste or a pasted path gives the window, and
which images go with each message, sent, queued, steered or given back. Against `ScriptedOrchestrator`; the clipboard
is a stand-in, never the owner's. These carry over what the old window's image tests checked of this side."""

import asyncio
import dataclasses
import json

import pytest

from agent_bridge.chat import clipboard, images
from agent_bridge.chat.contract import (
    CallFailed, GivenBack, ImageAttachment, McpChangeReady, Notice, OrchestratorError, SessionEnded, SessionReady, SteerReturned, TurnEnded, TurnStarted, Waiting)
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import NEW, ScriptedOrchestrator
from agent_bridge.chat.settings import Settings
from agent_bridge.chat.session import Session
from test_session import READY, Starter, Window, make, ready, turn  # noqa: F401 - `make` is a fixture

PNG = b"\x89PNG\r\n\x1a\n"


def picture(n, size=0):
    return ImageAttachment(data=(PNG + b"picture %d " % n).ljust(size, b"x"), media_type="image/png")


def sends(agent):
    return [call.args for call in agent.calls if call.name == "send"]


async def paste(one, image, draft=""):
    """The paste-image key with `image` in the stand-in clipboard, the box holding `draft`."""
    one.clipboard_reader = lambda: image
    return await one.paste_image(draft)


async def crowd(one, draft=""):
    """As many new images as the store holds, pasted with `draft` in the box: every image that neither the box nor a
    message waiting marks is dropped to make room."""
    for n in range(images.MAX_HELD):
        assert await paste(one, picture(100 + n), draft) is not None


async def settled(window, agent, count):
    for _ in range(300):
        if len(sends(agent)) >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never sent {count}: {window.told}")


# --- the paste key, and the message that carries it ---


async def test_a_pasted_image_is_a_mark_and_the_message_carries_it_alone_or_with_others(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    first = await paste(one, picture(1))
    assert first == images.mark(1)
    await one.submit(f"{first} look")
    await window.until(TurnEnded)
    assert sends(agent)[-1] == (f"{first} look", (picture(1),))
    two, three = await paste(one, picture(2)), await paste(one, picture(3))
    await one.submit(two + three)  # a message of images alone
    await window.until(TurnEnded, 2)
    assert sends(agent)[-1] == (two + three, (picture(2), picture(3)))
    await one.close()


async def test_a_copied_image_file_is_read_when_pasted_and_the_route_gets_its_bytes(make, tmp_path):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xffjpeg bytes")
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, ImageAttachment(path=str(photo), media_type="image/jpeg"))
    photo.unlink()  # read when it was pasted: nothing is read at send time
    await one.submit(mark)
    await window.until(TurnEnded)
    assert sends(agent) == [(mark, (ImageAttachment(data=b"\xff\xd8\xffjpeg bytes", media_type="image/jpeg"),))]
    await one.close()


@pytest.mark.parametrize("fault, line", [
    (clipboard.ClipboardError(clipboard.HELD), clipboard.HELD),
    (clipboard.ClipboardError(clipboard.NO_TOOL), clipboard.NO_TOOL),
    (clipboard.PictureRefused(clipboard.NOT_READ), clipboard.NOT_READ),
])
async def test_a_clipboard_that_cannot_be_read_is_refused_with_its_one_line(make, tmp_path, fault, line):
    def unread():
        raise fault

    one, window = await make(clipboard_reader=unread)
    await window.until(SessionReady)
    with pytest.raises(OrchestratorError) as refused:
        await one.paste_image("")
    assert str(refused.value) == line and len(one.images) == 0
    await one.close()


async def test_a_clipboard_image_over_the_limit_is_refused_with_its_size(make, tmp_path):
    size = images.MAX_IMAGE_BYTES + 1
    one, window = await make(clipboard_reader=lambda: picture(1, size))
    await window.until(SessionReady)
    with pytest.raises(OrchestratorError) as refused:
        await one.paste_image("")
    assert str(refused.value) == images.TOO_LARGE.format(size=size, limit=images.MAX_IMAGE_BYTES)
    assert len(one.images) == 0
    await one.close()


async def test_on_a_route_without_images_the_clipboard_is_not_read_and_the_line_says_so(make, tmp_path):
    asked = []
    agent = ScriptedOrchestrator(ready(images=False))
    one, window = await make(Starter(tmp_path, claude=[agent]), clipboard_reader=lambda: asked.append(1) or picture(1))
    await window.until(SessionReady)
    with pytest.raises(OrchestratorError, match=images.NO_IMAGES):
        await one.paste_image("")
    assert asked == [] and len(one.images) == 0
    await one.close()


async def test_a_paste_before_the_session_is_ready_says_to_wait(make, tmp_path):
    gate = asyncio.Event()
    agent = ScriptedOrchestrator(READY)
    start = agent.start

    async def later(options):
        await gate.wait()
        await start(options)

    agent.start = later
    one = Session(Starter(tmp_path, claude=[agent]), "claude", Settings(path=None), History(tmp_path / "h.jsonl"),
                  tmp_path / "state", clipboard_reader=lambda: picture(1))
    window = Window(one)
    starting = asyncio.create_task(one.start())
    await asyncio.sleep(0.05)
    with pytest.raises(OrchestratorError, match=images.NOT_READY):
        await one.paste_image("")
    gate.set()
    await starting
    await window.until(SessionReady)
    assert await one.paste_image("") == images.mark(1)
    await one.close()


async def test_marks_on_a_route_that_no_longer_takes_images_go_as_text_and_a_line_says_they_were_not_sent(
        make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    agent.push(ready(images=False))  # the session's facts change: it takes no images now
    await window.until(SessionReady, 2)
    await one.submit(mark)
    await window.until(Notice(images.NOT_SENT))
    assert sends(agent) == [(mark, ())]
    await one.close()


async def test_a_typed_mark_the_store_does_not_hold_is_sent_as_text_and_nothing_is_said(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("[Image #4] is what I call it")
    await window.until(TurnEnded)
    assert sends(agent) == [("[Image #4] is what I call it", ())]
    assert not window.of(Notice) and not window.of(CallFailed)
    await one.close()


async def test_images_larger_together_than_a_message_carries_refuse_it_and_nothing_goes(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    size = images.MAX_MESSAGE_IMAGE_BYTES // 4 + 1  # each over the limit of a paste: held as the old test held them
    marks = [images.mark(one.images.add(picture(n, size))) for n in range(4)]
    text = " ".join(marks)
    with pytest.raises(OrchestratorError) as refused:  # the window keeps the text in the box
        await one.submit(text)
    assert str(refused.value) == images.TOO_LARGE_TOGETHER.format(size=4 * size, limit=images.MAX_MESSAGE_IMAGE_BYTES)
    assert sends(agent) == [] and not one.busy
    await one.close()


# --- a pasted path ---


async def test_a_pasted_image_path_attaches_the_file_and_the_message_carries_its_bytes(make, tmp_path):
    photo = tmp_path / "red picture.png"
    photo.write_bytes(PNG + b"png bytes")
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await one.attach_image(f'"{photo}"', "look at ")
    assert mark == images.mark(1)
    await one.submit(f"look at {mark}")
    await window.until(TurnEnded)
    assert sends(agent) == [(f"look at {mark}", (ImageAttachment(data=PNG + b"png bytes"),))]
    await one.close()


async def test_a_pasted_path_that_names_no_picture_here_is_text_and_no_file_is_looked_for_elsewhere(
        make, tmp_path, monkeypatch):
    notes = tmp_path / "notes.txt"
    notes.write_text("words", encoding="utf-8")
    one, window = await make()
    await window.until(SessionReady)
    for text in (str(tmp_path / "missing.png"), str(notes), "file://[broken/a.png", "file:///1:/a.png"):
        assert await one.attach_image(text, "") is None, text
    looked = []
    monkeypatch.setattr(images, "read_file", lambda path: looked.append(path))
    for text in ("\\/server/share/x.png", "\\??\\UNC\\server\\share\\x.png", "/??\\UNC/server\\share/x.png",
                 "file:///%3F%3F/UNC/server/share/x.png", '"\\??\\UNC\\server\\share\\x.png"'):
        assert await one.attach_image(text, "") is None, text
    assert looked == [] and len(one.images) == 0
    await one.close()


async def test_a_pasted_image_path_that_cannot_be_attached_says_why_and_holds_nothing(make, tmp_path):
    photo, big, fake = tmp_path / "red.png", tmp_path / "big.png", tmp_path / "notes.png"
    photo.write_bytes(PNG + b"png bytes")
    big.write_bytes(b"x" * (images.MAX_IMAGE_BYTES + 1))
    fake.write_bytes(b"just some text\n")
    one, window = await make()
    await window.until(SessionReady)
    for path, line in ((big, images.TOO_LARGE.format(size=images.MAX_IMAGE_BYTES + 1, limit=images.MAX_IMAGE_BYTES)),
                       (fake, images.NOT_A_PICTURE.format(path=str(fake)))):
        with pytest.raises(OrchestratorError) as refused:
            await one.attach_image(str(path), "")
        assert str(refused.value) == line
    await one.close()
    agent = ScriptedOrchestrator(ready(images=False))
    two, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    with pytest.raises(OrchestratorError, match=images.NO_IMAGES):
        await two.attach_image(str(photo), "")
    assert len(one.images) == 0 and len(two.images) == 0
    await two.close()


# --- a message that comes back, or waits, keeps its image ---


async def test_a_send_refused_as_busy_keeps_its_image_for_when_it_is_sent_again(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    from agent_bridge.chat.contract import Busy
    send, refused = agent.send, []

    async def once_busy(text, attachments=()):
        if not refused:
            refused.append(text)
            raise Busy("Not settled yet.")
        await send(text, attachments)

    agent.send = once_busy
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    with pytest.raises(OrchestratorError):
        await one.submit(f"{mark} look")
    await crowd(one, f"{mark} look")  # it is back in the box
    await one.submit(f"{mark} look")
    await window.until(TurnEnded)
    assert sends(agent)[-1] == (f"{mark} look", (picture(1),))
    await one.close()


async def test_a_message_steered_into_the_turn_carries_its_image(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn()], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    mark = await paste(one, picture(1))
    await one.submit(f"{mark} look")
    assert [c.args for c in agent.calls if c.name == "steer"] == [("steer-1", f"{mark} look", (picture(1),))]
    await one.close()


async def test_a_steer_stopped_with_its_turn_comes_back_and_keeps_its_image(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn("a"), turn("b")], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    mark = await paste(one, picture(1))
    await one.submit(f"{mark} look")
    await crowd(one)  # while it goes into the turn
    await one.interrupt()  # the stand-in returns it `stopped`, then ends the turn
    await window.until(GivenBack(f"{mark} look"))
    await window.until(TurnEnded)
    await crowd(one, f"{mark} look")  # back in the box
    await one.submit(f"{mark} look")
    await settled(window, agent, 2)
    assert sends(agent)[-1] == (f"{mark} look", (picture(1),))
    await one.close()


async def test_a_steer_of_an_image_alone_that_failed_comes_back_with_its_image(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn()], delay=0.5)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    mark = await paste(one, picture(1))
    await one.submit(mark)
    agent.push(SteerReturned("steer-1", "failed", "The agent refused it."))
    await window.until(GivenBack(mark))
    assert images.for_message(one.images, mark, True).attachments == (picture(1),)
    await one.close()


async def test_a_steer_back_with_no_turn_and_a_queued_message_go_next_with_their_images(make, tmp_path):
    agent = ScriptedOrchestrator(ready(steer=True), [turn("a"), turn("b"), turn("c")], delay=0.3)
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("first")
    await window.until(TurnStarted)
    steered = await paste(one, picture(1))
    await one.submit(f"{steered} look")
    agent.push(SteerReturned("steer-1", "no_turn"))
    await window.until(Waiting((f"{steered} look",), ()))
    await crowd(one)  # while it waits in the queue
    await settled(window, agent, 2)
    assert sends(agent)[1] == (f"{steered} look", (picture(1),))
    await window.until(TurnEnded, 2)
    await one.close()
    queues = ScriptedOrchestrator(READY, [turn("a"), turn("b")], delay=0.3)
    two, window = await make(Starter(tmp_path, claude=[queues]))
    await window.until(SessionReady)
    await two.submit("first")
    await window.until(TurnStarted)
    queued = await paste(two, picture(2))
    await two.submit(f"{queued} more")
    await window.until(Waiting((f"{queued} more",), ()))
    await crowd(two)
    await settled(window, queues, 2)
    assert sends(queues)[-1] == (f"{queued} more", (picture(2),))
    await two.close()


async def test_a_message_refused_while_a_switch_is_on_its_way_keeps_its_image(make, tmp_path):
    agent = ScriptedOrchestrator(ready(sessions=True), [turn()])

    async def new_session():  # the new session comes later
        pass

    agent.new_session = new_session
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("/clear")
    mark = await paste(one, picture(1))
    with pytest.raises(OrchestratorError):
        await one.submit(f"{mark} look")
    await crowd(one, f"{mark} look")
    agent.push(dataclasses.replace(ready(sessions=True), session_id="s2"))
    await window.until(SessionReady, 2)
    await one.submit(f"{mark} look")
    await window.until(TurnEnded)
    assert sends(agent) == [(f"{mark} look", (picture(1),))]
    await one.close()


async def test_a_clear_asked_while_a_message_is_queued_is_refused_and_the_message_goes_with_its_image(make, tmp_path):
    """The old window put the queue back in the box at a switch asked mid-turn; here a switch waits for the turn, so
    what is queued is never put back by it and goes with its image."""
    agent = ScriptedOrchestrator(ready(sessions=True), [[TurnStarted("t1")], turn("t2")], switches={NEW: []})
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("hi")
    await window.until(TurnStarted)
    mark = await paste(one, picture(1))
    await one.submit(f"{mark} more")
    await window.until(Waiting((f"{mark} more",), ()))
    await crowd(one)
    with pytest.raises(OrchestratorError, match="A turn is running"):
        await one.submit("/clear")
    agent.push(TurnEnded("t1"))
    await settled(window, agent, 2)
    assert sends(agent)[-1] == (f"{mark} more", (picture(1),)) and not window.of(GivenBack)
    await one.close()


async def test_the_command_lines_message_given_back_at_the_end_and_an_image_pasted_meanwhile_both_stay(make, tmp_path):
    agent = ScriptedOrchestrator(dataclasses.replace(READY, history_follows=True))  # its history never comes
    one, window = await make(Starter(tmp_path, claude=[agent]), message="look at [Image #1] and [Image #2]")
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    assert mark == images.mark(3)  # no number the waiting message holds
    assert not images.for_message(one.images, "look at [Image #1] and [Image #2]", True).attachments
    await crowd(one, mark)
    agent.push(SessionEnded("crashed", 1))
    await window.until(GivenBack("look at [Image #1] and [Image #2]"))
    assert images.for_message(one.images, mark, True).attachments == (picture(1),)
    await one.close()


# --- recalled messages, the history and the end ---


async def test_a_message_sent_again_in_the_same_window_carries_its_image_and_the_history_holds_no_bytes(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    await one.submit(f"{mark} look")
    await window.until(TurnEnded)
    await one.submit(f"{mark} look")  # recalled with Up
    await window.until(TurnEnded, 2)
    assert sends(agent) == [(f"{mark} look", (picture(1),))] * 2
    saved = (tmp_path / "history.jsonl").read_text(encoding="utf-8")
    assert {json.loads(line)["text"] for line in saved.splitlines()} == {f"{mark} look"}
    assert "picture" not in saved
    await one.close()
    assert len(one.images) == 0  # dropped at exit


@pytest.mark.parametrize("earlier", [
    ["[Image #1] look"],
    ["compare [Image #1] with [Image #2]"],
    ["look [Image #" + "9" * 3000 + "]"],
    ["see [Image #999998]"],
    ["see [Image #999999]"],
    ["see [Image #999999]", "and [Image #1000000]"],
    ["see [Image #999999]", "and [Image #1000000] [Image #1000001]", "[Image #1000003]"],
    ["[Image #1] [Image #2]", "one typed by hand: [Image #3000000]"],
])
async def test_a_mark_from_an_earlier_window_is_plain_text_and_no_new_image_takes_its_number(make, tmp_path, earlier):
    history = History(tmp_path / "history.jsonl")
    for text in earlier:
        history.add(text)
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    (number,) = images.numbers_in(mark)
    assert number not in {n for text in earlier for n in images.numbers_in(text)}
    for text in earlier:
        assert not one.images.resolve(text)
    await one.submit(earlier[-1])  # recalled, the new picture taken out of the box
    await window.until(TurnEnded)
    assert sends(agent) == [(earlier[-1], ())]
    assert not window.of(Notice) and not window.of(CallFailed)
    await one.close()


async def test_a_mark_typed_by_hand_and_sent_is_not_the_number_of_a_later_image(make, tmp_path):
    agent = ScriptedOrchestrator(READY, [turn()])
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    await one.submit("as in [Image #1] and [Image #2]")
    await window.until(TurnEnded)
    assert sends(agent) == [("as in [Image #1] and [Image #2]", ())]
    assert await paste(one, picture(1)) == images.mark(3)
    assert not one.images.resolve("as in [Image #1] and [Image #2]")
    await one.close()


@pytest.mark.parametrize("where", ["before", "after"])
async def test_a_mark_changes_nothing_about_an_mcp_line(make, tmp_path, where):
    agent = ScriptedOrchestrator(ready(mcp_edit=True))
    one, window = await make(Starter(tmp_path, claude=[agent]))
    await window.until(SessionReady)
    mark = await paste(one, picture(1))
    line = f"{mark} /mcp add srv tool" if where == "before" else f"/mcp add srv tool {mark}"
    assert await one.submit(line) is False
    await window.until(McpChangeReady)
    assert [c.name for c in agent.calls].count("prepare_mcp_change") == 1 and sends(agent) == []
    assert one.history.entries == []
    await one.close()

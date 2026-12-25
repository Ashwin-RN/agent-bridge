"""abc from the phone (`chat/discord/`): a real `Session` on a played agent, with the phone beside it, against Discord as
`played_discord.py` plays it on this machine. Nothing here reaches Discord."""

import asyncio
import contextlib
import dataclasses
import json
import os
import sys
import time

import pytest

from agent_bridge.chat.contract import (
    Activity, ApprovalClosed, ApprovalOption, ApprovalRequested, Cleared, GivenBack, Notice, OrchestratorError, Question, QuestionOption, Resuming,
    SessionReady, TaskUpdated, TurnEnded, TurnStarted)
from agent_bridge.chat.discord import phone as phone_mod, wire, words
from agent_bridge.chat.discord.phone import Phone
from agent_bridge.chat.discord.wire import Discord, Refused
from agent_bridge.chat.history import History
from agent_bridge.chat.remote import Remote
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Session
from agent_bridge.chat.settings import Settings
from agent_bridge.stream_events import StreamEvent
from agent_bridge.nesting import process_identity
from played_discord import CHANNEL, OWNER, TOKEN, PlayedDiscord
from test_session import READY, Starter, Window, sent

YES_NO = (ApprovalOption("allow", "Allow", "allow_once", wording="Yes"), ApprovalOption("deny", "Deny", "deny", wording="No"))


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(wire, "BACK_OFF", 0.02)
    monkeypatch.setattr(wire, "ANEW", (0.0, 0.02))
    monkeypatch.setattr(wire, "PAUSE", 0.02)
    monkeypatch.setattr(phone_mod, "AGAIN", 0.05)


def says(text, turn="t", **more):
    return [TurnStarted(turn), Activity(StreamEvent("message", text=text)), TurnEnded(turn, **more)]


@contextlib.asynccontextmanager
async def beside(tmp_path, *turns, discord=None, shared=None, rc="/rc", waits=True, pc=""):
    """A session on an agent that plays `turns`, its window, and the chat put on Discord with `rc` (None: it is not),
    once it is there when `waits`: (discord, session, window, agent). `shared`: a Discord another chat is on."""
    async with contextlib.nullcontext(shared) if shared else discord or PlayedDiscord() as played:
        agent = ScriptedOrchestrator(READY, list(turns))
        session = Session(Starter(tmp_path / "work", claude=[agent]), "claude", Settings(path=None),
                          History(tmp_path / "history.jsonl"), tmp_path / "state")
        session.remote = Remote(session, lambda **chat: Phone(
            session, Discord(TOKEN, api=played.api, gateway=played.gateway), OWNER, tmp_path / "state", (TOKEN,), pc=pc, **chat))
        window = Window(session)
        await session.start()
        await window.until(SessionReady)
        if rc is not None:
            await session.submit(rc)
            if waits:
                await window.until(said("is on Discord now"))
        try:
            yield played, session, window, agent
        finally:
            await session.close()


def said(words):
    return lambda event: isinstance(event, Notice) and words in event.text


def kept(tmp_path):
    return json.loads((tmp_path / "state" / "chat" / phone_mod.FILE_NAME).read_text())


async def test_a_message_from_the_phone_goes_to_the_agent_and_its_answer_comes_back_with_a_ping(tmp_path):
    async with beside(tmp_path, says("It is **done**.")) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.write("build it")
        answer = await discord.until("It is **done**.")
        assert sent(agent) == ["build it"]
        assert f"<@{OWNER}>" in answer["content"] and answer["allowed_mentions"] == {"users": [OWNER]}
        assert answer["flags"] == 0 and answer["channel_id"] == discord.thread
        await discord.until(lambda: discord.gone)  # "Working…", with its Stop, is there only while it works
        assert [m["content"] for m in discord.gone] == ["Working…"] and discord.gone[0]["flags"] == phone_mod.SILENT
        await discord.until(lambda: discord.threads[discord.thread].endswith("build it"))  # it names the thread


async def test_the_window_and_the_phone_are_told_the_same(tmp_path):
    async with beside(tmp_path, says("Hello.")) as (discord, session, window, agent):
        await session.submit("from the window")
        await discord.until("> from the window")
        await discord.until("Hello.")
        assert (await window.until(TurnEnded)).turn_id == "t"


async def test_only_the_owner_is_heard_and_only_in_this_thread(tmp_path):
    async with beside(tmp_path, says("Right."), says("Wrong.")) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.write("from another", author="100000000000000099")
        discord.write("in the channel", thread=CHANNEL)
        discord.write("mine")
        await discord.until("Right.")
        assert sent(agent) == ["mine"]


async def test_a_picture_is_said_not_to_be_taken_and_its_words_go_in(tmp_path):
    async with beside(tmp_path, says("Right.")) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.write("look at this", attachments=[{"filename": "x.png"}])
        discord.write("", attachments=[{"filename": "note.ogg"}])
        await discord.until(lambda: discord.said().count(phone_mod.TEXT_ONLY) == 2)
        await discord.until("Right.")
        assert sent(agent) == ["look at this"]


async def test_no_command_and_no_shell_line_goes_in_from_the_phone(tmp_path):
    async with beside(tmp_path, says("Right.")) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        ran = []
        session._shell = ran.append
        for text in ("!del x", " !del x", "/clear", "  /mode bypass"):
            discord.write(text)
        await discord.until(lambda: discord.said().count(phone_mod.NO_COMMANDS) == 4)
        assert not ran and sent(agent) == [] and not window.of(Cleared)


async def test_stop_stops_the_turn_it_belongs_to(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")], [TurnStarted("t2")]) as (discord, session, window, agent):
        stopped = []
        agent.interrupt = lambda: _note(stopped)
        await discord.until("is open on the PC")
        discord.write("build it")
        first = await discord.until("Working…")
        await discord.press(first, "Stop", author="100000000000000099")
        await discord.press(first, "Stop")
        await discord.until(lambda: stopped)
        agent.push(TurnEnded("t", "interrupted"))
        await discord.until("*Stopped.*")
        await session.submit("again")
        await discord.until(lambda: any(m["content"] == "Working…" and m["id"] != first["id"] for m in discord.messages.values()))
        await discord.until(lambda: first["id"] not in discord.messages)
        await discord.press(first, "Stop")  # an old button, still on the screen
        await discord.until(lambda: any(b and b.get("type") == 4 for _, p, b in discord.asked if "interactions" in p))
        assert len(stopped) == 1


async def _note(stopped):
    stopped.append(True)


def answers(agent):
    return [(*call.args, call.kwargs.get("answers")) for call in agent.calls if call.name == "answer"]


def asks(kind="command", **more):
    return ApprovalRequested("r1", kind, "Run it", YES_NO, **more)


async def test_an_approval_is_two_buttons_and_the_press_is_the_answer(tmp_path):
    ask = asks(detail="npm test", heading="Bash command")
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("npm test")
        assert "Bash command" in shown["content"] and f"<@{OWNER}>" in shown["content"]
        assert [b["label"] for b in shown["components"][0]["components"]] == ["Yes", "No"]
        await discord.press(shown, "Yes", author="100000000000000099")
        await asyncio.sleep(0.1)
        assert not answers(agent)
        await discord.press(shown, "Yes")
        await discord.until(lambda: answers(agent))
        assert answers(agent) == [("r1", "allow", None)]
        agent.push(ApprovalClosed("r1"))
        await discord.until("**Yes**")
        assert shown["components"] == []


async def test_a_button_an_earlier_window_left_answers_nothing(tmp_path):
    async with beside(tmp_path, [TurnStarted("t"), asks(detail="npm test")]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("npm test")
        button = shown["components"][0]["components"][0]
        button["custom_id"] = "00000000:" + button["custom_id"].partition(":")[2]  # the same place in another window's count
        await discord.press(shown, "Yes")
        await discord.until(lambda: any(b and b.get("type") == 4 for _, p, b in discord.asked if "interactions" in p))
        assert not answers(agent)


async def test_an_approval_answered_in_the_window_loses_its_buttons(tmp_path):
    async with beside(tmp_path, [TurnStarted("t"), asks(detail="npm test")]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("npm test")
        agent.push(ApprovalClosed("r1"))
        await discord.until("answered on the PC")
        assert shown["components"] == []
        # a press that was on its way
        discord.tell("INTERACTION_CREATE", {"id": "5", "token": "it", "channel_id": discord.thread, "member": {"user": {"id": OWNER}},
                                            "data": {"custom_id": "x:ask:1:0"}})
        await discord.until(lambda: any(p == "/interactions/5/it/callback" and b["type"] == 4 for _, p, b in discord.asked))
        assert not answers(agent)


async def test_an_edit_is_asked_by_the_files_name_without_its_diff(tmp_path):
    ask = asks("edit", detail="src/x.py\nnew line", diff="@@ -1 +1 @@\n-old line\n+new line",
               heading="Edit file", about="src/x.py", question="Do you want to make this edit to x.py?")
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Do you want to make this edit to x.py?")
        assert not any("new line" in str(body) for _, _, body in discord.asked)


async def test_questions_are_menus_and_a_message_is_an_answer_of_ones_own(tmp_path):
    questions = (Question("q1", "Which colour?", "Colour", (QuestionOption("Red", "warm"), QuestionOption("Blue")), multi_select=True),
                 Question("q2", "Which name?", "Name", (QuestionOption("Ann"),)))
    ask = asks("question", questions=questions)
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("Which colour?")
        await discord.press(shown, "Colour", values=["0", "1"])
        await asyncio.sleep(0.1)
        assert not answers(agent)  # the other is open still
        discord.write("Bob")
        await discord.until(lambda: answers(agent))
        assert answers(agent)[0] == ("r1", "allow", {"q1": ("Red", "Blue"), "q2": ("Bob",)})
        assert sent(agent) == ["build it"]


async def test_a_jobs_end_and_the_wait_for_a_limit_are_told(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        agent.push(TaskUpdated("j", "started", kind="agent", name="look-up"), TaskUpdated("s", "started", kind="shell", label="ls"),
                   TaskUpdated("s", "finished", kind="shell"), TaskUpdated("j", "finished", kind="agent", name="look-up"))
        told = await discord.until("The job \"look-up\" is done.")
        assert f"<@{OWNER}>" in told["content"] and sum(said.startswith("The job ") for said in discord.said()) == 1
        session.tell(Resuming("2030-01-01T10:00:00+00:00"))
        await discord.until("<t:1893492000:f>")
        session.tell(Resuming(None))
        await discord.until(lambda: any("<t:" in m["content"] for m in discord.gone))


async def test_what_the_phone_sent_and_abc_gave_back_is_said(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await window.until(TurnStarted)
        await discord.until("Working…")
        discord.write("and then this")
        await discord.until(lambda: session.queue)
        session._give_queue_back()
        await discord.until("Not sent, and back in the prompt on the PC:\n> and then this")


async def test_a_long_answer_comes_in_parts_and_a_very_long_one_as_a_file(tmp_path):
    long = "\n".join(f"line {n} " + "x" * 60 for n in range(60))
    longer = "\n".join(f"row {n} " + "y" * 60 for n in range(400))
    async with beside(tmp_path, says(long), says(longer, "t2")) as (discord, session, window, agent):
        await session.submit("one")
        last = await discord.until("line 59 ")
        parts = [m for m in discord.messages.values() if "line " in m["content"]]
        assert len(parts) == 3 and [f"<@{OWNER}>" in m["content"] for m in parts] == [False, False, True]
        assert "\n".join(m["content"] for m in parts).removesuffix(f"\n<@{OWNER}>") == long and last is parts[-1]
        await session.submit("two")
        await discord.until("The rest is in the file.")
        assert 'filename="answer.md"' in discord.files[0][0] and discord.files[0][1] == longer


async def test_what_is_written_while_the_connection_is_gone_is_read_when_it_is_back(tmp_path):
    for resumes in (True, False):
        discord = PlayedDiscord()
        async with beside(tmp_path / str(resumes), says("One."), says("Two.", "t2"), discord=discord) as (_, session, window, agent):
            await discord.until("is open on the PC")
            discord.write("first")
            await discord.until("One.")
            discord.resumes = resumes
            discord.drop()
            discord.write("second")
            await discord.until("Two.", seconds=9)
            assert sent(agent) == ["first", "second"]  # once each


async def test_a_message_written_as_the_thread_opens_is_read_once(tmp_path):
    discord = PlayedDiscord()
    discord.at_once = ("is open on the PC", "first")
    discord.resumes = False
    async with beside(tmp_path, says("One."), says("Two.", "t2"), discord=discord) as (_, session, window, agent):
        await discord.until("One.")
        discord.drop()
        discord.says_it_again = True  # and what it missed comes twice
        discord.write("second", heard=False)
        await discord.until("Two.", seconds=9)
        await asyncio.sleep(0.1)
        assert sent(agent) == ["first", "second"] and not session.queue


async def test_a_line_gone_dead_is_noticed_and_made_again():
    async with PlayedDiscord(beat=0.05) as discord:
        put, discord._put = discord._put, lambda writer, what: put(writer, what) if what["op"] != 11 else None  # no beat is answered
        events = Discord(TOKEN, api=discord.api, gateway=discord.gateway).events()
        async with asyncio.timeout(5):
            async for name, _ in events:
                if name == "RESUMED":
                    break
        await events.aclose()
        assert any(said["op"] == 6 and said["d"]["session_id"] == "g1" for said in discord.heard)


@pytest.mark.parametrize("code, word", [(4004, "token"), (4014, "Message Content Intent")])
async def test_a_refusal_for_good_is_said_once_and_the_conversation_goes_on(tmp_path, code, word):
    discord = PlayedDiscord()
    discord.close_with = code
    async with beside(tmp_path, says("Hello."), discord=discord, waits=False) as (_, session, window, agent):
        await window.until(said(word))
        await session.submit("build it")
        await window.until(TurnEnded)
        assert sum(said["op"] == 2 for said in discord.heard) == 1


@pytest.mark.parametrize("trouble", [(429, {"retry_after": 0.05}), (502, None)])
async def test_discord_slowing_abc_down_or_failing_loses_nothing(tmp_path, trouble):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until(lambda: "> build it" in discord.said() and len(discord.threads[discord.thread]) > len("work"))
        discord.answers = [trouble, trouble]
        agent.push(Activity(StreamEvent("message", text="Here it is.")), TurnEnded("t"))
        await discord.until("Here it is.", seconds=6)


async def test_a_fault_of_the_phones_leaves_the_conversation_alone(tmp_path):
    discord = PlayedDiscord()
    async with beside(tmp_path, says("Hello."), discord=discord) as (_, session, window, agent):
        await discord.until("is open on the PC")
        discord.tell("MESSAGE_CREATE", {"channel_id": discord.thread, "author": {"id": OWNER}, "id": "no number", "content": "x"})
        await window.until(lambda e: "Discord stopped (ValueError)" in getattr(e, "text", ""))
        await session.submit("build it")
        await window.until(TurnEnded)


def test_no_diff_and_no_key_goes_out(monkeypatch):
    monkeypatch.setenv("SOME_SERVICE_API_KEY", "plain-words-as-a-key")
    text = ("Before\n```diff\n-old\n+new\n```\nBetween\n```\ndiff --git a/x b/x\n+new\n```\n```python\nprint(1)\n```\n"
            f"{TOKEN} and plain-words-as-a-key and sk-ant-abcdefghijklmnop1234 and nvapi-abcdefghijklmnopqrst\n"
            "MY_TOKEN=abcdefgh12345\n-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\nAfter")
    said = words.fit(text, (TOKEN,))
    for kept in ("Before", "Between", "```python\nprint(1)\n```", "MY_TOKEN=", "After"):
        assert kept in said
    for left_out in ("old", "new", TOKEN, "plain-words", "abcdefghijk", "abcdefgh12345", "nabc"):
        assert left_out not in said


def test_a_code_block_cut_in_two_is_whole_in_each_part():
    code = "\n".join(f"row {n}" for n in range(80)) + "\n" + "z" * 500
    parts = words.parts(f"Look:\n```python\n{code}\n```\nThat is all. \U0001F600", 300)
    assert all(words.size(part) <= 300 and part.count("```") % 2 == 0 for part in parts)
    assert all(part.startswith("```python\n") for part in parts[1:-1])
    inside = [line for part in parts for line in part.split("\n") if not line.startswith("```")]
    assert [line for line in inside if line.startswith("row")] == [f"row {n}" for n in range(80)]
    assert sum(line.count("z") for line in inside) == 500 and inside[-1].startswith("That is all.")


async def test_a_request_that_is_refused_says_why_and_never_the_key():
    async with PlayedDiscord() as discord:
        discord.answers = [(403, {"message": "Missing Permissions"})]
        with pytest.raises(Refused, match="Missing Permissions") as refused:
            await Discord(TOKEN, api=discord.api, gateway=discord.gateway).request("POST", f"/channels/{CHANNEL}/messages", {})
        assert refused.value.status == 403 and TOKEN not in str(refused.value)


KEY = "sk-ant-abcdefghijklmnop1234"


async def test_no_key_stands_in_a_button_or_a_menu(tmp_path):
    plain = ApprovalRequested("r1", "command", "Run it", (ApprovalOption("a", "Yes", "allow_once", wording=f"Yes, with {KEY}"),), detail="x")
    menu = ApprovalRequested("r2", "question", "Which?", YES_NO, questions=(
        Question("q", f"Which of {KEY}?", f"Of {KEY}", (QuestionOption(f"One {KEY}", f"It is {KEY}"), QuestionOption("Two"))),))
    async with beside(tmp_path, [TurnStarted("t"), menu]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("Which of")
        await discord.press(shown, f"Of {words.KEY}", values=["0"])
        await discord.until(lambda: answers(agent))
        assert answers(agent) == [("r2", "allow", {"q": (f"One {KEY}",)})]  # the agent gets the answer whole
        agent.push(ApprovalClosed("r2"))
        await discord.until(f"**One {words.KEY}**")
        agent.push(plain)
        assert (await discord.until("Run it"))["components"][0]["components"][0]["label"] == f"Yes, with {words.KEY}"
        assert not any(KEY in str(body) for _, _, body in discord.asked)


async def test_a_diff_the_owner_pasted_on_the_pc_and_a_long_text_are_not_repeated(tmp_path):
    async with beside(tmp_path, says("Right."), says("Again.", "t2")) as (discord, session, window, agent):
        await session.submit("look:\n```diff\n-old\n+secret plan\n```\nand\ndiff --git a/x b/x\n@@ -1 +1 @@\n-old\n+secret plan\n\nwhat is it?")
        shown = await discord.until("> look:")
        assert "secret plan" not in shown["content"] and shown["content"].endswith("> what is it?")
        await discord.until("Right.")
        await session.submit("a pasted file " + "z" * 5000)
        assert len((await discord.until("> a pasted file"))["content"]) < 400


async def test_the_stop_of_a_turn_that_is_over_does_not_stop_the_next(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")], [TurnStarted("t2")]) as (discord, session, window, agent):
        stopped = []
        agent.interrupt = lambda: _note(stopped)
        await session.submit("one")
        first = await discord.until("Working…")
        await asyncio.sleep(0.05)
        discord.answers = [(429, {"retry_after": 0.4})] * 2  # the message with the button stands a while longer
        agent.push(TurnEnded("t"))
        await window.until(TurnEnded)
        await session.submit("two")
        await discord.press(first, "Stop")
        await discord.until(lambda: any(b and b.get("type") == 4 for _, p, b in discord.asked if "interactions" in p))
        assert not stopped


async def test_an_edit_whose_words_do_not_name_its_files_names_them(tmp_path):
    ask = ApprovalRequested("r1", "edit", "Fix the typo", YES_NO, detail="a diff", input={"changes": [
        {"path": "src/a.py", "diff": "+secret"}, {"path": "src/b.py", "diff": "+secret"}]})
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("Fix the typo")
        assert "`src/a.py`\n`src/b.py`" in shown["content"] and "secret" not in shown["content"]


async def test_all_that_was_written_during_a_long_absence_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_mod, "PAGE", 2)
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.write("first")
        await window.until(TurnStarted)
        discord.resumes = False
        discord.drop()
        for n in range(5):
            discord.write(f"missed {n}", heard=False)
        await discord.until(lambda: len(session.queue) == 5, seconds=6)
        assert session.queue == [f"missed {n}" for n in range(5)]


async def test_a_question_without_a_menu_is_answered_in_writing(tmp_path):
    questions = tuple(Question(f"q{n}", f"Question {n}?", f"Q{n}", (QuestionOption("Red"), QuestionOption("Blue")), allow_text=False)
                      for n in range(6))
    async with beside(tmp_path, [TurnStarted("t"), asks("question", questions=questions)]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("Question 5?")
        assert len(shown["components"]) == 5
        for n in range(4):
            await discord.press(shown, f"Q{n}", values=["0"])
        await discord.until(lambda: sum("interactions" in p for _, p, _ in discord.asked) == 4)
        discord.write("green")
        await discord.until(phone_mod.CHOOSE)
        discord.write("blue")
        discord.write("Red")
        await discord.until(lambda: answers(agent))
        assert answers(agent)[0][-1] == {**{f"q{n}": ("Red",) for n in range(4)}, "q4": ("Blue",), "q5": ("Red",)}


async def test_nothing_is_kept_for_a_phone_that_is_gone(tmp_path):
    discord = PlayedDiscord()
    discord.close_with = 4004
    async with beside(tmp_path, discord=discord, waits=False) as (_, session, window, agent):
        await window.until(said("token"))
        await asyncio.sleep(0.05)
        assert len(session._readers) == 1  # the window's


def test_a_code_block_with_an_endless_name_is_cut_all_the_same():
    parts = words.parts("```" + "a" * 285 + "\n" + "b" * 3000 + "\n```", 300)
    assert all(words.size(part) <= 300 for part in parts) and sum(part.count("b") for part in parts) == 3000
    assert len(parts) < 20  # its name is not said again in each, so there is room for what it holds


async def test_a_new_name_and_a_pin_are_no_messages(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.write("a better name", type=4)
        discord.write("", type=6)
        discord.write("a reply", type=19)
        await discord.until(lambda: sent(agent))
        assert sent(agent) == ["a reply"] and phone_mod.TEXT_ONLY not in discord.said()


async def test_a_long_question_can_be_settled(tmp_path):
    long = (ApprovalOption("a", "Yes", "allow_once", wording="Yes, and " + "always " * 20), *YES_NO)
    ask = ApprovalRequested("r1", "plan", "Go on with this plan?", long, detail="step\n" * 3000)
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("The rest is in the file")
        await discord.press(shown, shown["components"][0]["components"][0]["label"])
        await discord.until(lambda: answers(agent))
        agent.push(ApprovalClosed("r1"))
        await discord.until(lambda: not shown["components"])
        assert "**Yes, and always" in shown["content"]


async def test_all_a_tool_would_send_is_there_before_the_yes(tmp_path):
    sent = {"to": "a@b.example", "body": "word " * 300, "bcc": "the last thing sent"}
    ask = ApprovalRequested("r1", "mcp", "Use send of mail", YES_NO, input=sent, detail=json.dumps(sent, indent=2))
    async with beside(tmp_path, [TurnStarted("t"), ask]) as (discord, session, window, agent):
        await session.submit("write to them")
        await discord.until("Use send of mail")
        shown = await discord.until("the last thing sent")
        assert shown["components"]  # the yes stands under the last of it


async def test_a_key_can_be_refused_from_the_phone_and_not_given_there(tmp_path):
    async with beside(tmp_path, [TurnStarted("t"), asks("key", detail="Change .env")]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("Paste it at the PC")
        assert [b["label"] for b in shown["components"][0]["components"]] == ["No"]
        await discord.press(shown, "No")
        await discord.until(lambda: answers(agent))
        assert answers(agent) == [("r1", "deny", None)]


async def test_a_message_given_back_is_not_taken_for_another_that_holds_its_words(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Working…")
        for text in ("ok", "ok", "more"):
            discord.write(text)
        await discord.until(lambda: len(session.queue) == 3)
        session.tell(GivenBack("look\nat it"))
        session.tell(GivenBack("ok\nmore"))
        await discord.until(f"{phone_mod.NOT_SENT}\n> more")
        assert sum(phone_mod.NOT_SENT in said for said in discord.said()) == 2


async def test_a_new_session_begins_at_discords_own_address(tmp_path, monkeypatch):
    opened, first = [], wire.Socket.open

    async def noted(url):
        opened.append(url.removesuffix(wire.QUERY))
        return await first(discord.gateway + wire.QUERY)

    monkeypatch.setattr(wire.Socket, "open", noted)
    discord = PlayedDiscord()
    discord.elsewhere, discord.resumes = "wss://gateway-one.discord.gg/", False
    async with beside(tmp_path, discord=discord) as (_, session, window, agent):
        await discord.until("is open on the PC")
        discord.drop()
        await discord.until(lambda: len(opened) == 3, seconds=8)
        assert opened == [discord.gateway, "wss://gateway-one.discord.gg", discord.gateway]


def test_a_fence_inside_a_diff_does_not_end_it():
    inside = "Here:\n```diff\n # How to\n ```\n+secret plan\n ```(x)\n-old\n```\nAnd `a` too.\n```one line```\nso:\n```diff\n+secret\n```"
    assert words.fit(inside) == f"Here:\n{words.DIFF}\nAnd `a` too.\n```one line```\nso:\n{words.DIFF}"


async def test_an_answer_of_discords_that_breaks_off_is_asked_for_again(tmp_path):
    async with beside(tmp_path, says("Hello.")) as (discord, session, window, agent):
        await discord.until("is open on the PC")
        discord.cuts = 2
        discord.write("build it")
        await discord.until("Hello.")
        assert sum("Hello." in said for said in discord.said()) == 1


async def test_a_connection_that_says_nothing_is_left(tmp_path, monkeypatch):
    monkeypatch.setattr(wire, "OPEN_SECONDS", 0.3)
    discord = PlayedDiscord()
    discord.mute = 1
    async with beside(tmp_path, discord=discord):
        await discord.until("is open on the PC")


async def test_a_phone_that_stops_says_so_in_the_thread(tmp_path):
    async with beside(tmp_path, says("Hello.")) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Hello.")
        discord.resumes, discord.close_with = False, 4014
        discord.drop()
        await discord.until(phone_mod.NOT_READ)


async def test_an_answer_the_agent_did_not_take_can_be_given_again(tmp_path):
    async with beside(tmp_path, [TurnStarted("t"), asks("command", detail="ls")]) as (discord, session, window, agent):
        await session.submit("build it")
        shown = await discord.until("ls")
        take, agent.answer = agent.answer, _refuse
        await discord.press(shown, "Yes")
        await discord.until("not now")
        agent.answer = take
        await discord.press(shown, "Yes")
        await discord.until(lambda: answers(agent))


async def _refuse(*_, **__):
    raise OrchestratorError("not now")


async def test_an_answer_that_comes_in_pieces_alone_is_that_turns(tmp_path):
    def pieces(turn, *texts):
        return [TurnStarted(turn), *(Activity(StreamEvent("message_delta", text=text)) for text in texts), TurnEnded(turn)]

    async with beside(tmp_path, pieces("t", "First ", "answer."), pieces("t2", "Second.")) as (discord, session, window, agent):
        await session.submit("one")
        await discord.until("First answer.")
        await session.submit("two")
        assert (await discord.until("Second."))["content"].startswith("Second.")


@pytest.mark.parametrize("text, kept", [
    ("api_key=hunter2hunter2", "api_key="), ("password: hunter2hunter2", "password: "),
    ('"client_secret": "hunter2hunter2"', '"client_secret": "'), ("postgres://me:hunter2hunter2@host/db", "postgres://me:"),
    ("as it was:\n    @@ -1 +1 @@\n    -old\n    +hunter2hunter2", "as it was:\n" + words.DIFF)])
def test_more_that_looks_like_a_key_or_a_diff_stays_here(text, kept):
    said = words.fit(text)
    assert "hunter2" not in said and said.startswith(kept)


async def test_no_chat_is_there_until_it_is_asked_for(tmp_path):
    async with beside(tmp_path, says("Hello."), rc=None) as (discord, session, window, agent):
        await session.submit("build it")
        await window.until(TurnEnded)
        await asyncio.sleep(0.1)
        assert not discord.asked and not discord.heard
        with pytest.raises(OrchestratorError, match="not on Discord"):
            await session.submit("/rc off")


async def test_a_chat_taken_off_leaves_nothing_there_and_goes_on_here(tmp_path):
    async with beside(tmp_path, says("One."), says("Two.", "t2"), says("Three.", "t3")) as (discord, session, window, agent):
        await session.submit("first")
        await discord.until("One.")
        with pytest.raises(OrchestratorError, match="is on Discord"):
            await session.submit("/rc")
        await session.submit("/rc off")
        await window.until(said("is off Discord"))
        assert not discord.threads and not discord.messages and kept(tmp_path) == {} and discord.left_with == 1000
        await session.submit("second")
        await window.until(lambda e: isinstance(e, TurnEnded) and e.turn_id == "t2")
        assert not discord.messages
        await session.submit("/rc")  # and there again
        await discord.until("is open on the PC")
        discord.write("third")
        await discord.until("Three.")
        assert sent(agent) == ["first", "second", "third"]


async def test_the_windows_end_takes_the_chat_off(tmp_path):
    discord = PlayedDiscord()
    async with beside(tmp_path, says("One."), discord=discord) as (_, session, window, agent):
        await session.submit("first")
        await discord.until("One.")
    assert not discord.threads and not discord.messages and kept(tmp_path) == {}


async def test_the_next_chat_is_not_there_by_itself(tmp_path):
    async with beside(tmp_path, says("One."), [TurnStarted("t2")]) as (discord, session, window, agent):
        await session.submit("first")
        await discord.until("One.")
        old = discord.thread
        session.tell(Cleared())
        await window.until(said(phone_mod.LEFT))
        await discord.until(lambda: not discord.messages)
        discord.threads[old] = "one that was slow to go"
        discord.write("for the old one", thread=old)
        await session.submit("second")
        await asyncio.sleep(0.1)
        assert sent(agent) == ["first", "second"] and not discord.said()
        await session.submit("/rc")
        await discord.until("is open on the PC")


@pytest.mark.parametrize("told", [True, False])
async def test_a_thread_deleted_on_the_phone_takes_the_chat_off_and_harms_nothing(tmp_path, told):
    async with beside(tmp_path, says("One."), says("Two.", "t2")) as (discord, session, window, agent):
        await session.submit("first")
        await discord.until("One.")
        await discord.until(lambda: len(discord.gone) == 1)
        if told:
            discord.delete()
            await window.until(said(phone_mod.DELETED))  # at once, with nothing to send
            await session.submit("second")
        else:
            discord.threads.clear()  # the word of it never came
            await session.submit("second")
            await window.until(said(phone_mod.DELETED))
        await window.until(lambda e: isinstance(e, TurnEnded) and e.turn_id == "t2")
        await discord.until(lambda: kept(tmp_path) == {})
        assert sent(agent) == ["first", "second"] and not any(m["channel_id"] == CHANNEL for m in discord.messages.values())


async def test_a_chat_put_there_while_it_works_can_be_stopped_from_there(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")], rc=None) as (discord, session, window, agent):
        stopped = []
        agent.interrupt = lambda: _note(stopped)
        await session.submit("build it")
        await window.until(TurnStarted)
        await session.submit("/rc")
        await discord.press(await discord.until("Working…"), "Stop")
        await discord.until(lambda: stopped)


async def test_the_thread_has_the_name_it_was_given(tmp_path):
    async with beside(tmp_path, says("One."), rc="/rc the login page") as (discord, session, window, agent):
        await session.submit("first")
        await discord.until("One.")
        await discord.until(lambda: discord.gone)
        assert list(discord.threads.values()) == ["the login page"]


async def test_two_chats_have_a_thread_each(tmp_path):
    async with beside(tmp_path, says("One.")) as (discord, session, window, agent):
        first = discord.thread
        async with beside(tmp_path, says("Two."), shared=discord) as (_, _, _, other):
            second = discord.thread
            discord.write("for one", thread=first)
            discord.write("for two", thread=second)
            assert (await discord.until("One."))["channel_id"] == first and (await discord.until("Two."))["channel_id"] == second
            assert sent(agent) == ["for one"] and sent(other) == ["for two"]
        assert list(discord.threads) == [first] == list(kept(tmp_path))


async def test_what_a_window_left_behind_goes_with_the_next_rc_and_a_live_ones_stays(tmp_path):
    ended = await asyncio.create_subprocess_exec(sys.executable, "-c", "")
    await ended.wait()
    discord = PlayedDiscord()
    windows = {"11": {"pid": ended.pid, "process": "win:1"}, "12": {"pid": os.getpid(), "process": "of another process, once"},
               "13": {"pid": os.getpid(), "process": process_identity(os.getpid())}, "14": {}}
    path = tmp_path / "state" / "chat" / phone_mod.FILE_NAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({thread: {"channel": CHANNEL, **of} for thread, of in windows.items()}))
    discord.threads.update(dict.fromkeys(windows, "old"))
    async with beside(tmp_path, discord=discord):
        await discord.until(lambda: list(kept(tmp_path)) == ["13", discord.thread])
        assert list(discord.threads) == ["13", discord.thread]


async def test_a_thread_that_cannot_be_deleted_now_goes_with_the_next_rc(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_mod, "CLOSE_WAIT", 0.3)
    async with beside(tmp_path) as (discord, session, window, agent):
        old, discord.answers = discord.thread, [(429, {"retry_after": 30})]
        await session.submit("/rc off")
        await window.until(said("could not be deleted now"))
        assert list(kept(tmp_path)) == [old]
        await session.submit("/rc")
        await discord.until(lambda: len(discord.threads) == 1 and discord.thread != old)


async def test_a_chat_taken_off_as_it_is_being_put_there_leaves_nothing(tmp_path):
    discord = PlayedDiscord()
    discord.slow["/messages"] = 0.3
    async with beside(tmp_path, discord=discord, waits=False) as (_, session, window, agent):
        await discord.until(lambda: discord.messages)  # it is made there, and nobody here knows it yet
        await session.submit("/rc off")
        await window.until(said("is off Discord"))
        assert not discord.threads and not discord.messages and kept(tmp_path) == {}


async def test_an_opening_that_broke_off_goes_on_where_it_was(tmp_path):
    discord = PlayedDiscord()
    discord.cut_paths = ["/messages", "/threads", "/messages"]
    async with beside(tmp_path, says("Hello."), discord=discord) as (_, session, window, agent):
        discord.write("build it")
        await discord.until("Hello.")
        assert len(discord.threads) == 1 and sum("is open on the PC" in said for said in discord.said()) == 1


async def test_a_bot_in_no_server_is_said_and_asked_for_no_more(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_mod, "SERVER_WAIT", 0.3)
    async with beside(tmp_path, discord=PlayedDiscord(servers=0), waits=False) as (discord, session, window, agent):
        await window.until(said("in no server of yours"))
        assert not discord.asked


async def test_with_the_bot_in_several_servers_nothing_is_put_in_any(tmp_path):
    async with beside(tmp_path, discord=PlayedDiscord(servers=2), waits=False) as (discord, session, window, agent):
        await window.until(said("in 2 servers"))
        assert not discord.asked


async def test_a_chat_left_as_it_is_being_put_there_takes_no_other_there(tmp_path):
    async with beside(tmp_path, says("Two."), rc=None) as (discord, session, window, agent):
        await session.remote.turn("", folder="work", working=lambda: False)
        session._cleared()  # before anything of it has begun
        await window.until(said(phone_mod.LEFT))
        await session.submit("second")
        await window.until(TurnEnded)
        assert not discord.asked
        await session.submit("/rc")
        await discord.until("is open on the PC")


@pytest.mark.parametrize("pressed", [False, True])
async def test_what_the_phone_began_is_done_to_its_end_though_the_thread_goes(tmp_path, pressed):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        begun, ended = asyncio.Event(), asyncio.Event()

        async def slow(*_):
            begun.set()
            await asyncio.sleep(0.3)
            ended.set()

        if pressed:
            await session.submit("build it")
            session.interrupt = slow
            asyncio.get_running_loop().create_task(discord.press(await discord.until("Working…"), "Stop"))
        else:
            session.submit = slow
            discord.write("build it")
        async with asyncio.timeout(5):
            await begun.wait()
            discord.delete()
            await window.until(said(phone_mod.DELETED))
            assert not ended.is_set()
            await ended.wait()


async def test_a_message_answers_no_question_that_was_not_there_yet(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Working…")
        answered = []

        async def answer(number, option, answers=None):
            answered.append(answers)

        def went_in(text):
            return lambda: text in [*session.queue, *sent(agent)]

        session.answer = answer
        earlier = discord.id()  # of a message that comes late, as after a lost connection
        discord.answers = [(429, {"retry_after": 0.5})]  # the question takes a while to get there
        agent.push(ApprovalRequested("q", "question", "Which one?", YES_NO, questions=(
            Question("a", "Which one?", options=(QuestionOption("Red"), QuestionOption("Blue"))),)))
        await asyncio.sleep(0.1)
        discord.tell("MESSAGE_CREATE", {"id": discord.id(), "channel_id": discord.thread, "author": {"id": OWNER}, "content": "one"})
        await discord.until(went_in("one"))
        phone = session.remote._phone
        await discord.until(lambda: all(ask.message for ask in phone._asks.values()), seconds=6)
        phone._last = 0  # it reads what it missed
        discord.tell("MESSAGE_CREATE", {"id": earlier, "channel_id": discord.thread, "author": {"id": OWNER}, "content": "two"})
        await discord.until(went_in("two"))
        assert not answered
        discord.write("Blue")
        await discord.until(lambda: answered)
        assert answered == [{"a": ["Blue"]}]


async def test_discord_turned_off_in_a_terminal_takes_the_chats_off(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_mod, "LOOK", 0.05)
    async with beside(tmp_path, says("One.")) as (discord, session, window, agent):
        session.remote._phone.allowed = lambda: False
        await window.until(said(phone_mod.TURNED_OFF))
        await discord.until(lambda: not discord.messages and not discord.threads)
        await session.submit("first")
        await window.until(TurnEnded)


async def test_a_thread_deleted_while_the_connection_is_gone_is_noticed_when_it_is_back(tmp_path):
    async with beside(tmp_path) as (discord, session, window, agent):
        discord.resumes = False
        discord.threads.clear()
        discord.drop()
        await window.until(said(phone_mod.DELETED))


async def test_a_long_paste_as_the_first_message_does_not_hold_the_window(tmp_path):
    async with beside(tmp_path, says("One.")) as (discord, session, window, agent):
        began = time.monotonic()
        await session.submit("a word or two " * 20_000)
        await discord.until(lambda: discord.threads[discord.thread].endswith("…"))
        assert time.monotonic() - began < 3 and len(discord.threads[discord.thread]) == 100


async def test_a_diff_as_the_first_message_does_not_name_the_thread(tmp_path):
    async with beside(tmp_path, says("One.")) as (discord, session, window, agent):
        await session.submit("diff --git a/x b/x\n@@ -1 +1 @@\n-old secret plan\n+new")
        await discord.until(lambda: discord.threads[discord.thread] != "work")
        assert discord.threads[discord.thread] == "work: [a diff, left out]"


async def test_what_discord_does_not_take_is_said_in_the_window(tmp_path):
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Working…")
        await discord.until(lambda: discord.threads[discord.thread] != "work")
        discord.answers = [(400, {"message": "Invalid Form Body", "code": 50035})]
        agent.push(ApprovalRequested("r", "command", "Run it", YES_NO, detail="npm test"))
        await window.until(said("Invalid Form Body"))


async def test_one_old_thread_that_will_not_go_does_not_keep_the_others(tmp_path):
    discord = PlayedDiscord()
    path = tmp_path / "state" / "chat" / phone_mod.FILE_NAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"11": {"channel": CHANNEL}, "12": {"channel": CHANNEL}}))
    discord.threads["12"] = "old"
    answer = discord._answer
    discord._answer = lambda method, path, *more: (
        (403, {"message": "Missing Access", "code": 50001}) if method == "DELETE" and path.endswith("/11") else answer(method, path, *more))
    async with beside(tmp_path, discord=discord):
        await discord.until(lambda: list(kept(tmp_path)) == ["11", discord.thread])
        assert list(discord.threads) == [discord.thread]


async def test_no_key_in_the_folders_name_goes_out(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "folder-named-like-a-key")
    async with beside(tmp_path, rc=None) as (discord, session, window, agent):
        session.starter.cwd = str(tmp_path / "folder-named-like-a-key")
        session.agent.ready = dataclasses.replace(session.agent.ready, cwd=session.starter.cwd)
        await session.submit("/rc")
        await window.until(said("is on Discord now"))
        assert "folder-named" not in json.dumps([discord.messages, discord.threads])


async def test_working_goes_though_discord_was_out_of_reach_just_then(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_mod, "AGAIN", 0.1)
    async with beside(tmp_path, [TurnStarted("t")]) as (discord, session, window, agent):
        await session.submit("build it")
        await discord.until("Working…")
        await discord.until(lambda: discord.threads[discord.thread] != "work")
        delete, faults = session.remote._phone._delete, [OSError("away"), OSError("away")]

        async def away(message):
            if faults:
                raise faults.pop()
            await delete(message)

        session.remote._phone._delete = away
        agent.push(Activity(StreamEvent("message", text="Built.")), TurnEnded("t"))
        await discord.until("Built.")
        await discord.until(lambda: "Working…" not in discord.said())
        assert not faults


async def test_a_chat_whose_phone_stopped_leaves_nothing_there_once_it_is_left(tmp_path):
    async with beside(tmp_path) as (discord, session, window, agent):
        discord.resumes, discord.close_with = False, 4014
        discord.drop()
        await discord.until(phone_mod.NOT_READ)
        await window.until(said("Message Content Intent"))
        discord.close_with = None
        session._cleared()
        await discord.until(lambda: not discord.messages and not discord.threads)
        await asyncio.sleep(0.05)
        with pytest.raises(OrchestratorError, match="not on Discord"):
            await session.submit("/rc off")
        await session.submit("/rc")
        await discord.until("is open on the PC")


async def test_an_answer_that_sends_abc_elsewhere_is_no_yes():
    async with PlayedDiscord() as discord:
        discord.answers = [(307, None)]
        with pytest.raises(Refused, match="307"):
            await Discord(TOKEN, api=discord.api, gateway=discord.gateway).request("DELETE", "/channels/1")


async def test_the_chats_of_two_pcs_are_told_apart_by_the_names_the_pcs_were_given(tmp_path):
    async with beside(tmp_path / "a", says("One."), pc="study") as (discord, session, *_):
        async with beside(tmp_path / "b", shared=discord, pc="laptop", rc="/rc login page"):
            await session.submit("first")
            await discord.until(lambda: any(name.endswith("first") for name in discord.threads.values()))
            assert list(discord.threads.values()) == ["study · work: first", "laptop · login page"]
            assert ["study" in words for words in discord.said() if "is open on" in words] == [True, False]
        assert list(discord.threads.values()) == ["study · work: first"]

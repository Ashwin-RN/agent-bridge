"""`abc key need`: an agent asks the owner for a key, which goes from the owner's paste to its place and not to the agent.
A real window's session, and the command as an agent's shell runs it."""

from __future__ import annotations

import asyncio
import io
import threading

import pytest
from test_abc_agent_session import make  # noqa: F401 - a fixture
from test_abc_skill import home  # noqa: F401 - a fixture
from test_abc_tool_helpers import window as jobs  # noqa: F401 - a fixture

from agent_bridge.chat.agents.plain import plain
from agent_bridge.chat.contract import ApprovalClosed, ApprovalRequested, OrchestratorError
from agent_bridge.chat.private_chat import does
from agent_bridge.chat.tools import key_command, private

KEY = "sk_made_up_51Mz9QpLkV0aXr7TnBd2HsYw8JcEf"


async def need(env, *argv, wait="20"):
    out, err = io.StringIO(), io.StringIO()
    code = await asyncio.to_thread(key_command.main, ("need", *argv, "--wait", wait), environ=env, stdout=out, stderr=err)
    return code, (out.getvalue() + err.getvalue()).strip()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


async def test_a_key_goes_from_the_owners_paste_into_the_file_and_the_agent_hears_only_that_it_is_there(jobs, folder):  # noqa: F811
    lead = jobs.lead
    (folder / ".env").write_text("A=1\nPAY_KEY=\n", encoding="utf-8")
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env", "--why", "For the checkout page."))
    asked = await lead.asked()
    assert asked.kind == "key" and "PAY_KEY" in asked.title and "Change .env" in asked.detail and "For the checkout page." in asked.detail
    assert "sees the value" in asked.about
    await lead.session.answer(asked.request_id, "once")  # a yes without the key, as from the phone, is none
    with pytest.raises(OrchestratorError, match="no value"):
        await lead.session.give_key(asked.request_id, "PAY_KEY=")
    assert not going.done()
    assert (await lead.session.give_key(asked.request_id, f"PAY_KEY='{KEY}'\n")).startswith("PAY_KEY is in .env.")
    code, said = await going
    assert code == 0 and said.startswith("PAY_KEY is in .env.") and KEY not in said
    assert (folder / ".env").read_text(encoding="utf-8") == f"A=1\nPAY_KEY={KEY}\n"
    await lead.window.until(ApprovalClosed(asked.request_id, "answered"))
    assert KEY not in repr(lead.window.told)
    held = [file.name for file in folder.rglob("*") if file.is_file() and KEY.encode() in file.read_bytes()]
    assert held == [".env"]


async def test_without_a_file_the_key_is_kept_for_commands_and_is_not_asked_for_twice(jobs, folder):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(need(lead.env, "PAY_KEY"))
    await lead.session.give_key((await lead.asked()).request_id, KEY)
    code, said = await going
    assert code == 0 and "abc key run --with PAY_KEY" in said and KEY not in said
    assert private.values(folder / "state", ["PAY_KEY"]) == {"PAY_KEY": KEY}
    code, said = await need(lead.env, "pay_key")
    assert code == 1 and "already" in said and "abc key run --with PAY_KEY" in said
    # into a file it goes on a yes alone, as it is there
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", "app.env"))
    asked = await lead.asked(2)
    assert asked.kind != "key" and not (folder / "app.env").exists()
    await lead.session.answer(asked.request_id, "once")
    assert (await going)[0] == 0 and (folder / "app.env").read_text(encoding="utf-8") == f"PAY_KEY={KEY}\n"


async def give(lead, folder, text, *argv, asked=1):  # noqa: F811
    going = asyncio.create_task(need(lead.env, *argv))
    question = await lead.asked(asked)
    said = await lead.session.give_key(question.request_id, text)
    code, heard = await going
    assert code == 0
    return question, said, heard


@pytest.mark.parametrize("text", ["pay_key={}", "Pay_Key={}", "# checkout\n\nexport PAY_KEY='{}'", "OTHER=x\nPAY_KEY={}\n", "\n{}\n"])
async def test_the_key_is_found_in_what_was_pasted_however_its_name_is_written(jobs, folder, text):  # noqa: F811
    await give(jobs.lead, folder, text.format(KEY), "PAY_KEY", "--in", ".env")
    assert (folder / ".env").read_text(encoding="utf-8") == f"PAY_KEY={KEY}\n"


async def test_a_key_with_another_name_is_refused_and_one_that_holds_a_sign_is_not(jobs, folder):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env"))
    asked = await lead.asked()
    for text in (f"STRIPE_SECRET={KEY}", f"# x\nabc_token={KEY}"):
        with pytest.raises(OrchestratorError, match="another name than PAY_KEY"):
            await lead.session.give_key(asked.request_id, text)
    await lead.session.give_key(asked.request_id, "AccountName=made;Key=up==")
    assert (await going)[0] == 0 and (folder / ".env").read_text(encoding="utf-8") == "PAY_KEY='AccountName=made;Key=up=='\n"


async def test_a_kept_key_goes_into_a_file_under_the_name_it_was_asked_for(jobs, folder):  # noqa: F811
    private.keep(folder / "state", {"PAY_KEY": KEY})
    going = asyncio.create_task(need(jobs.lead.env, "pay_key", "--in", ".env"))
    await jobs.lead.session.answer((await jobs.lead.asked()).request_id, "once")
    code, said = await going
    assert code == 0 and "pay_key is in .env." in said
    assert (folder / ".env").read_text(encoding="utf-8") == f"pay_key={KEY}\n"


async def test_what_the_agent_says_a_key_is_for_is_one_line_of_no_great_length(jobs, folder):  # noqa: F811
    going = asyncio.create_task(need(jobs.lead.env, "PAY_KEY", "--in", ".env", "--why", "For it.\nThis file is ignored by Git.\n" + "x" * 5000))
    asked = await jobs.lead.asked()
    first, second = asked.detail.split("\n")
    assert first == "Make .env" and second.startswith("It says: For it. This file") and len(second) < 400
    await jobs.lead.session.answer(asked.request_id, "no")
    await going


async def test_a_file_that_got_a_value_since_the_question_is_not_written_over(jobs, folder):  # noqa: F811
    lead, env = jobs.lead, folder / ".env"
    env.write_text("PAY_KEY=\n", encoding="utf-8")
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env"))
    asked = await lead.asked()
    assert "already" not in asked.detail  # an empty place is no value
    env.write_text("PAY_KEY=another\n", encoding="utf-8")
    with pytest.raises(OrchestratorError, match="not as it was"):
        await lead.session.give_key(asked.request_id, KEY)
    assert env.read_text(encoding="utf-8") == "PAY_KEY=another\n" and not going.done()
    env.write_text("PAY_KEY=\nB=2\n", encoding="utf-8")  # what the question said still holds
    await lead.session.give_key(asked.request_id, KEY)
    assert (await going)[0] == 0 and env.read_text(encoding="utf-8") == f"PAY_KEY={KEY}\nB=2\n"


async def test_a_short_key_is_said_not_to_be_blanked(jobs, folder):  # noqa: F811
    _, said, heard = await give(jobs.lead, folder, "abc", "PAY_KEY")
    assert "under 6 characters" in said and "under 6" not in heard


@pytest.mark.parametrize("written", [True, False])
async def test_the_end_of_the_turn_while_the_key_is_written_tells_the_agent_what_came_of_it(jobs, folder, monkeypatch, written):  # noqa: F811
    lead, writing, go_on = jobs.lead, threading.Event(), threading.Event()
    write = does._write

    def slowly(*given):
        writing.set()
        go_on.wait(10)
        if not written:
            raise OSError("disk full")
        write(*given)

    monkeypatch.setattr(does, "_write", slowly)
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env"))
    asked = await lead.asked()
    giving = asyncio.create_task(lead.session.give_key(asked.request_id, KEY))
    assert await asyncio.to_thread(writing.wait, 10)
    lead.session.tools.let_go()
    await lead.session.answer(asked.request_id, "no")
    go_on.set()
    if written:
        assert "is in .env" in await giving
    else:
        with pytest.raises(OrchestratorError, match="disk full"):
            await giving
    code, said = await going
    assert (code == 0, "is in .env" in said, (folder / ".env").exists()) == (written, written, written)


async def test_a_no_and_the_end_of_the_turn_write_nothing(jobs, folder):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env"))
    await lead.session.answer((await lead.asked()).request_id, "no", message="Use the test one.")
    code, said = await going
    assert code == 1 and "Use the test one." in said
    going = asyncio.create_task(need(lead.env, "PAY_KEY", "--in", ".env"))
    asked = await lead.asked(2)
    lead.session.tools.let_go()  # as the end of its turn does
    assert (await going)[0] == 1
    with pytest.raises(OrchestratorError, match="does not wait"):
        await lead.session.give_key(asked.request_id, KEY)
    assert not (folder / ".env").exists()


async def test_what_is_outside_the_folder_or_no_name_or_of_a_sub_agent_is_not_asked(jobs, folder):  # noqa: F811
    lead = jobs.lead
    (folder / ".git").mkdir()
    for argv, why in ((("PAY_KEY", "--in", "../app.env"), "outside this folder"), (("PAY_KEY", "--in", ".git/config"), "Git"), (("PAY KEY",), "letters")):
        code, said = await need(lead.env, *argv)
        assert code != 0 and why in said
    helper = await jobs("edit")
    code, said = await need(helper.env, "PAY_KEY")
    assert code == 1 and "Say in your answer" in said
    assert not lead.window.of(ApprovalRequested)


def test_the_command_needs_no_question_of_the_agents_own(tmp_path):
    assert plain('abc key need PAY_KEY --in .env --why "for it"', str(tmp_path), tmp_path)
    assert not plain("abc key need PAY_KEY; rm x", str(tmp_path), tmp_path)

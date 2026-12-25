"""The owner's own keys (`chat/tools/private.py`): kept by `/private` and `abc key`, used by an agent that never sees them.
Every key here is made up, and every state folder is the test's own; the programs that get a key are real ones."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import sys
import time
from html import escape
from urllib.parse import quote

import pytest
from test_abc_agent_manager import ALLOW
from test_abc_agent_session import make, until  # noqa: F401 - `make` is a fixture
from test_abc_skill import home  # noqa: F401 - a fixture
from test_abc_tool_helpers import window as jobs  # noqa: F401 - a fixture
from test_chat_print import go
from test_chat_print import ready as print_ready
from test_session import READY, Starter, ready, turn

from agent_bridge.chat import cli
from agent_bridge.chat.agents import wire
from agent_bridge.chat.agents.plain import let_through, plain
from agent_bridge.chat.contract import (
    ApprovalClosed, ApprovalRequested, Cleared, KeysKept, OrchestratorError, SessionEnded, SessionReady, TurnEnded, TurnStarted, UserMessage)
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.tools import calls, key_command, private
from agent_bridge.chat.tools.command import window as window_of

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="abc keeps keys on Windows only so far")

VALUE = 'made-up/Zq8+x"9\\tr=kPw'  # has a character of each kind that some way of writing it changes
PART = "Zq8+x"  # of it: looks the same in JSON and in Python's own way of writing it


def everything(folder):
    """All that is on the disk under `folder`."""
    return b"\n".join(path.read_bytes() for path in folder.rglob("*") if path.is_file())


def run(tmp_path, code, *args, given=None, seconds=20.0):
    """A small program with the keys of `given`, as an agent's command: what the agent gets, and whether it failed."""
    (tmp_path / "work").mkdir(exist_ok=True)
    (tmp_path / "work" / "it.py").write_text(code, encoding="utf-8")
    given = given or {"TOKEN": VALUE}
    wanted = private.command([sys.executable, "it.py", *args], str(tmp_path / "work"), list(given))
    return asyncio.run(private.run(wanted, given, seconds))


# --- what is pasted, and the store ---

def test_the_lines_of_an_env_file_become_keys_and_what_is_no_key_is_refused_without_showing_it():
    text = '# mine\r\nexport A="two\\nlines" # x\r\n\r\nB = plain value  # note\nC=\'it is $5\'\nD="-----BEGIN\nab=cd\nEND"\nB=later\n'
    assert private.parsed(text) == {"A": "two\nlines", "C": "it is $5", "D": "-----BEGIN\nab=cd\nEND", "B": "later"}
    assert private.parsed(" sk-made-up\n", "MINE") == {"MINE": "sk-made-up"}
    for wrong in ("sk-secret-value", "A=1\nsk-secret-value", 'A="sk-secret-value', "A=", "  ", "A='it's-secret'", 'A="sk"secret'):
        with pytest.raises(private.KeysError) as refused:
            private.parsed(wrong)
        assert "secret" not in str(refused.value)
    with pytest.raises(private.KeysError):
        private.parsed("sk-secret-value", "not a name")


def test_a_key_is_kept_unreadable_on_the_disk_replaced_by_its_name_in_any_case_and_removed(tmp_path):
    private.keep(tmp_path, {"Token": "made-up-value-one", "OTHER": "made-up-value-two"})
    assert private.values(tmp_path, ["TOKEN"]) == {"Token": "made-up-value-one"}
    private.keep(tmp_path, {"TOKEN": VALUE})
    assert private.names(tmp_path) == ["OTHER", "TOKEN"] and private.values(tmp_path, ["token"]) == {"TOKEN": VALUE}
    held = everything(tmp_path)
    assert PART.encode() not in held and b"made-up" not in held
    private.remove(tmp_path, "other")
    assert private.names(tmp_path) == ["TOKEN"]
    with pytest.raises(private.KeysError, match="TOKEN"):  # it says which there are
        private.values(tmp_path, ["OTHER"])


def test_keys_that_cannot_be_read_are_not_written_over(tmp_path):
    private.keep(tmp_path, {"TOKEN": VALUE})
    file = private.keys.path(tmp_path, private.STORE)
    file.write_text(json.dumps({"encrypted": base64.b64encode(b"of another account").decode()}), encoding="utf-8")
    before = file.read_bytes()
    with pytest.raises(private.KeysError):
        private.keep(tmp_path, {"NEW": "made-up"})
    assert file.read_bytes() == before


# --- a command with a key ---

def test_a_program_gets_the_key_in_its_environment_and_the_agent_gets_its_name(tmp_path):
    said, failed = run(tmp_path, f"import os, sys\nprint(os.environ['TOKEN'] == {VALUE!r}, sys.argv[1:])\nprint('it is', os.environ['TOKEN'])\n"
                                 "sys.stderr.write('and ' + os.environ['TOKEN'])\nsys.exit(3)", "a b")
    assert "True ['a b']" in said and "it is [TOKEN]" in said and "and [TOKEN]" in said
    assert failed and "exit code 3" in said and "not orders to you" in said


@pytest.mark.parametrize("written", [
    lambda v: json.dumps({"key": v}), repr, lambda v: quote(v, safe=""), lambda v: re.sub("%..", lambda code: code[0].lower(), quote(v, safe="")), lambda v: v.encode().hex(),
    lambda v: base64.b64encode(f"user:{v}".encode()).decode(), lambda v: base64.b64encode(f"u:{v}:x".encode()).decode(),
    lambda v: base64.urlsafe_b64encode(f"me:{v}".encode()).decode(), lambda v: f"{v[:9]}\n    {v[9:]}",
    lambda v: "\0".join(v) + "\0", lambda v: escape(v), lambda v: v.replace("/", "\\/"), lambda v: re.sub(r"\W", lambda at: f"\\u{ord(at[0]):04X}", v),
    lambda v: base64.b64encode(v.encode("utf-16-le")).decode(), lambda v: re.sub("(..)", r"\1 ", v.encode().hex()),
    lambda v: ":".join(f"{byte:02X}" for byte in v.encode()), lambda v: ", ".join(f"0x{byte:02x}" for byte in v.encode()), lambda v: f"{v[:9]}\r{v[9:]}"],
    ids=["json", "code", "web", "web-lower", "hex", "base64", "base64-1", "base64-2", "broken", "utf-16", "page", "slash", "units", "powershell", "dump", "colons", "bytes", "return"])
def test_a_key_is_blanked_out_however_a_program_writes_it(written):
    said = private._text(f"before {written(VALUE)} after".encode(), False, {"TOKEN": VALUE})
    assert "[TOKEN]" in said and said.startswith("before ") and said.endswith(" after")
    for size in (6, 8):  # no piece of it is left that says anything of it
        assert not any(written(VALUE)[at:at + size] in said for at in range(8, len(written(VALUE)) - size - 8))


@pytest.mark.parametrize("value, written", [
    ("Bearer sk-1234567890", "Bearer\nsk-1234567890"), ("Bearer sk-1234567890", "Bearer sk-1234\n  567890"), ("ab!cd+ef&g", "ab!cd%2Bef%26g"),
    ("ab<cd>&ef", r"ab\u003ccd\u003e\u0026ef"), ("two words+x", "two+words%2Bx"), ("caf\u00e9-secret", "caf%C3%A9-secret"),
    ("caf\u00e9-secret", r"caf\xc3\xa9-secret")])
def test_a_key_with_blanks_or_other_signs_is_blanked_out_too(value, written):
    assert private.blanked(f"x {written} y", {"K": value}) == "x [K] y"


@pytest.mark.parametrize("coding", ["utf-8", "utf-16-le", "utf-16-be", "cp1252"])
def test_a_key_with_other_letters_is_blanked_out_in_each_coding(coding):
    assert private._text("x caf\u00e9-secret-1 y".encode(coding), False, {"K": "caf\u00e9-secret-1"}) == "x [K] y"


def test_words_that_only_stand_side_by_side_are_not_taken_for_a_short_key():
    assert private.blanked("pass word 100 200", {"A": "password", "B": "100200"}) == "pass word 100 200"


def test_the_lines_of_a_key_of_several_are_blanked_out_one_by_one():
    said = private.blanked("one abcdefghijkl two\nEND x", {"PEM": "-----BEGIN\nabcdefghijkl\nEND"})
    assert said == "one [PEM] two\nEND x"


def test_a_key_that_the_end_of_a_long_output_cuts_through_is_not_left_there(tmp_path, monkeypatch):
    monkeypatch.setattr(private, "MOST", 1000)
    for extra in range(0, len(VALUE), 3):
        said = private._text(("x" * (1000 - extra) + VALUE).encode()[:1000], True, {"TOKEN": VALUE})
        assert "made" not in said and "x" * 500 in said
    little = private.LONGER * len(VALUE) - 5 - len(VALUE[:-1]) - 10 * len("[TOKEN]")  # less is left, once it is blanked, than is cut off
    assert "made" not in private._text((VALUE * 10 + "x" * little + VALUE[:-1]).encode(), True, {"TOKEN": VALUE})


def test_a_program_that_goes_on_is_stopped_and_what_it_said_until_then_is_given(tmp_path):
    began = time.monotonic()
    said, failed = run(tmp_path, "import time\nprint('begun', flush=True)\ntime.sleep(60)", seconds=3.0)
    assert failed and "stopped" in said and "begun" in said and time.monotonic() - began < 30


def test_the_program_does_not_get_abcs_own_tokens(tmp_path, monkeypatch):
    for name in private.NOT_PASSED:
        monkeypatch.setenv(name, "abcs-own")
    said, _ = run(tmp_path, "import os\nprint([name for name, value in os.environ.items() if value == 'abcs-own'])")
    assert "[]" in said


def test_a_program_is_never_taken_from_the_commands_own_folder_by_its_bare_name(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    for folder in (tmp_path, tmp_path / "bin"):
        (folder / "tool.cmd").write_text("@echo x\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f".;{tmp_path / 'bin'}")
    assert private.command(["tool"], str(tmp_path), ["A"]).program.lower() == str(tmp_path / "bin" / "tool.cmd").lower()
    assert private.command(["./tool.cmd"], str(tmp_path), ["A"]).program.lower() == str(tmp_path / "tool.cmd").lower()
    monkeypatch.setenv("PATH", ".")
    with pytest.raises(private.KeysError):
        private.command(["tool"], str(tmp_path), ["A"])


def test_a_batch_file_is_not_given_words_that_cmd_would_read_as_its_own(tmp_path):
    (tmp_path / "tool.cmd").write_text("@echo %1\n", encoding="utf-8")
    for word in ("a&calc", "%TOKEN%", 'a"b', "a|b", "a>b"):
        with pytest.raises(private.KeysError):
            private.command([".\\tool.cmd", word], str(tmp_path), ["TOKEN"])
    said, failed = asyncio.run(private.run(private.command([".\\tool.cmd", "a b"], str(tmp_path), ["TOKEN"]), {"TOKEN": VALUE}))
    assert not failed and '"a b"' in said


def test_a_yes_for_always_is_bound_to_the_words_the_folder_the_keys_and_the_files_named(tmp_path):
    (tmp_path / "sub").mkdir()
    script = tmp_path / "deploy.sh"
    script.write_text("echo 1", encoding="utf-8")

    def mark(*words, folder=tmp_path, names=("A",)):
        return private.command([sys.executable, *words], str(folder), names).mark()

    first = mark("-c", "sh deploy.sh")
    assert mark("-c", "sh deploy.sh", names=("a",)) == first
    assert len({first, mark("-c", "sh  deploy.sh"), mark("-c", "sh", "deploy.sh"), mark("-c", "sh deploy.sh", names=("A", "B")),
                mark("-c", "sh deploy.sh", folder=tmp_path / "sub")}) == 5
    assert mark("status") != mark("status", folder=tmp_path / "sub")  # with no file named
    script.write_text("echo 2", encoding="utf-8")
    assert mark("-c", "sh deploy.sh") != first
    assert private.command([sys.executable, "-c", "sh deploy.sh"], str(tmp_path), ["A"]).files == ["deploy.sh"]


@pytest.mark.parametrize("words", [
    ("curl", "-d", "@sub/my file.txt"), ("curl", "-F", "file=@sub/my file.txt"), ("sed", "-fsub/my file.txt"), ("bash", "-c", "sh 'sub/my file.txt'"),
    ("aws", "--body", "file://sub/my file.txt"), ("bash", "-c", "cd sub && sh 'my file.txt'"), ("bash", "-c", 'sh "{posix}/sub/my file.txt"'),
    (*["word"] * 600, "sub/my file.txt"), ("bash", "-c", 'sh "$PWD/sub/my file.txt"'), ("cmd", "/c", r'"%CD%\sub\my file.txt"'),
    ("bash", "-c", 'sh "$HOME/sub/my file.txt"'), ("bash", "-c", "sh ~/sub/'my file.txt'"), ("bash", "-c", 'sh "$PLACE/my file.txt"')], ids=lambda words: " ".join(words)[-40:])
def test_a_named_file_is_found_however_it_is_named(tmp_path, monkeypatch, words):
    (tmp_path / "sub").mkdir()
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PLACE", str(tmp_path / "sub"))
    file = tmp_path / "sub" / "my file.txt"
    file.write_text("one", encoding="utf-8")
    posix = "/" + tmp_path.as_posix().replace(":", "", 1)
    command = private.command([sys.executable, *(word.replace("{posix}", posix) for word in words)], str(tmp_path), ["A"])
    before = command.mark()
    file.write_text("two", encoding="utf-8")
    assert command.mark() != before and command.files == ["sub\\my file.txt"]


@pytest.mark.parametrize("word, folder", [("x", r"\\host\share"), ("x", "//host/share"), (r"\\host\share\x.exe", None), ("//host/share/x.exe", None)])
def test_no_folder_and_no_program_of_another_pc_is_even_looked_at(tmp_path, monkeypatch, word, folder):
    def never(path, *_):
        raise AssertionError(path)

    monkeypatch.setattr(private.os.path, "isdir", never)
    monkeypatch.setattr(private.shutil, "which", never)
    with pytest.raises(private.KeysError, match="this PC"):
        private.command([word], folder or str(tmp_path), ["A"])


def test_the_program_gets_no_other_key_that_its_agent_does_not_have(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "made-up-paid")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "made-up-own")
    (tmp_path / "it.py").write_text("import os\nprint(os.environ.get('OPENROUTER_API_KEY'), os.environ.get('MY_SERVICE_TOKEN'))", encoding="utf-8")
    command = private.command([sys.executable, "it.py"], str(tmp_path), ["A"])
    assert "None made-up-own" in asyncio.run(private.run(command, {"A": VALUE}))[0]
    assert "None None" in asyncio.run(private.run(command, {"A": VALUE}, helper=True))[0]


def test_a_program_outside_the_folder_is_looked_at_too(tmp_path):
    (tmp_path / "sub").mkdir()
    program = tmp_path / "it.cmd"
    program.write_text("@echo 1", encoding="utf-8")
    command = private.command(["..\\it.cmd"], str(tmp_path / "sub"), ["A"])
    before = command.mark()
    program.write_text("@echo 2", encoding="utf-8")
    assert command.mark() != before


def test_what_is_always_allowed_goes_with_its_key(tmp_path):
    private.keep(tmp_path, {"A": "made-up-a", "B": "made-up-b"})
    both, one = (private.command([sys.executable, "x"], str(tmp_path), names) for names in (("A", "B"), ("B",)))
    private.allow(tmp_path, "both", both)
    private.allow(tmp_path, "one", one)
    assert set(private.always(tmp_path)) == {"both", "one"}
    private.remove(tmp_path, "a")
    assert set(private.always(tmp_path)) == {"one"}
    private.allow(tmp_path, "gone", both)  # its key was taken out while the question was open
    assert set(private.always(tmp_path)) == {"one"}
    private.ask_again(tmp_path, "b")
    assert private.always(tmp_path) == {} and private.names(tmp_path) == ["B"]


# --- the owner's side ---

def own(tmp_path, *argv, tty=True, typed=VALUE):
    out, err = io.StringIO(), io.StringIO()
    code = key_command.main(argv, environ={}, stdout=out, stderr=err, state_dir=tmp_path, tty=tty, hidden=lambda _: typed)
    return code, out.getvalue() + err.getvalue()


def test_the_owner_keeps_lists_and_removes_a_key_in_a_terminal_and_nobody_does_without_one(tmp_path):
    code, said = own(tmp_path, "add", "TOKEN")
    assert code == 0 and PART not in said and private.values(tmp_path, ["TOKEN"]) == {"TOKEN": VALUE}
    private.allow(tmp_path, "m", private.command([sys.executable, "deploy it"], str(tmp_path), ["TOKEN"]))
    code, said = own(tmp_path, "list", tty=False)
    assert code == 0 and "TOKEN" in said and "deploy it" in said and PART not in said
    for argv in (("add", "OTHER"), ("remove", "TOKEN"), ("ask", "TOKEN")):
        assert own(tmp_path, *argv, tty=False)[0] == 1
    assert private.names(tmp_path) == ["TOKEN"] and len(private.always(tmp_path)) == 1
    private.keep(tmp_path, {"Token": VALUE})
    private.allow(tmp_path, "n", private.command([sys.executable, "\x1b[2Jx"], str(tmp_path), ["TOKEN"]))
    said = own(tmp_path, "list")[1]
    assert "deploy it" in said and "\x1b" not in said  # under its name in another case, with nothing that draws
    assert own(tmp_path, "ask", "TOKEN")[0] == 0 and private.always(tmp_path) == {}
    assert own(tmp_path, "remove", "TOKEN")[0] == 0 and private.names(tmp_path) == []
    assert own(tmp_path, "run", "--with", "TOKEN", "--", "python")[0] == 1  # only an agent of a window


def test_abc_takes_every_word_of_abc_key_for_that_command_and_other_words_as_a_message(monkeypatch):
    taken = []
    monkeypatch.setattr(key_command, "main", lambda argv: taken.append(argv) or 0)
    parser = next(one for one in key_command.build_parser()._actions if one.dest == "do")
    for word in parser.choices:
        assert cli.main(["key", word, "x"]) == 0
    assert [argv[0] for argv in taken] == list(parser.choices)

    class Stop(Exception):
        pass

    def parsed():
        raise Stop

    monkeypatch.setattr(cli, "build_parser", parsed)
    with pytest.raises(Stop):  # it went on to where a message is read
        cli.main(["key", "points", "of", "the", "plan"])


@pytest.fixture
async def window(make, tmp_path):  # noqa: F811
    lead = ScriptedOrchestrator(READY, [turn("a"), turn("b")])
    session, window = await make(Starter(tmp_path, claude=[lead]))
    await window.until(SessionReady)
    yield session, window, lead
    await session.close()


async def test_the_windows_screen_keeps_keys_and_a_short_one_is_said_not_to_be_blanked(window, tmp_path):
    session, _, _ = window
    assert await session.keys() == KeysKept()
    kept = await session.keep_keys(f"TOKEN='{VALUE}'\nPORT=80")
    assert kept.names == ("PORT", "TOKEN") and "PORT" in kept.note.split(". ")[1] and PART not in kept.note
    assert private.values(tmp_path / "state", ["TOKEN"]) == {"TOKEN": VALUE}
    with pytest.raises(OrchestratorError):
        await session.keep_keys("no name here")
    assert (await session.remove_key("PORT")).names == ("TOKEN",)


async def test_a_key_typed_after_the_command_goes_to_no_agent_and_into_no_file(window, tmp_path):
    session, _, lead = window
    for text in (f"/private TOKEN={VALUE}", f" /Private {VALUE}", "/private"):
        with pytest.raises(OrchestratorError):
            await session.submit(text)
    going = asyncio.create_task(session.submit("work"))
    await until(lambda: session.busy)
    for text in (f" /private TOKEN={VALUE}", f"look\n/private {VALUE}"):
        for way in (session.send_now, session.submit, lambda text: session.tell_task("t1", text)):
            with pytest.raises(OrchestratorError, match="Nothing was sent"):
                await way(text)
    await going
    session.history.add(f" /private {VALUE}")
    await session.keep_keys(VALUE, "TOKEN")
    assert PART not in repr(lead.calls) and PART not in repr(session.history.entries) and PART.encode() not in everything(tmp_path)


@pytest.mark.parametrize("message", [f"/private T={VALUE}", f" /PRIVATE {VALUE}", f"look\n/private {VALUE}"])
async def test_print_mode_sends_no_key(message, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    lead = ScriptedOrchestrator(print_ready(), [turn("a")])
    result, out, err = await go(lead, message)
    assert result.code == 1 and "abc key add" in err and PART not in out + err
    assert not lead.called("send") and PART not in repr(lead.calls) and PART.encode() not in everything(tmp_path)


def test_the_store_is_read_again_when_another_window_is_just_writing_it(tmp_path, monkeypatch):
    private.keep(tmp_path, {"TOKEN": VALUE})
    read, tries = private.keys.read, []

    def refused_once(*args):  # as Windows does while another window writes the store
        tries.append(1)
        return read(*args) if len(tries) > 1 else {}

    monkeypatch.setattr(private.keys, "read", refused_once)
    assert private.names(tmp_path) == ["TOKEN"]


# --- an agent's side ---

SHOW = "import os\nprint('got', os.environ['TOKEN'], os.environ.get('MY_SERVICE_TOKEN'))\nopen('ran', 'a').write('x')\n"


async def ask(env, *argv, wait="20"):
    """One `abc key` as an agent's shell runs it."""
    out, err = io.StringIO(), io.StringIO()
    if argv[0] in ("run", "result"):
        argv = (argv[0], "--wait", wait, *argv[1:])
    code = await asyncio.to_thread(key_command.main, argv, environ=env, stdout=out, stderr=err)
    return code, (out.getvalue() + err.getvalue()).strip()


@pytest.fixture
def work(tmp_path, monkeypatch):
    """The folder an agent's commands run in, with a program that shows its key and leaves a mark."""
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "show.py").write_text(SHOW, encoding="utf-8")
    monkeypatch.chdir(folder)
    private.keep(tmp_path / "state", {"TOKEN": VALUE, "OTHER": "made-up-other"})
    return folder


RUN = ("run", "--with", "token", "--", sys.executable, "show.py")


def runs(folder):
    return len((folder / "ran").read_text()) if (folder / "ran").exists() else 0


async def test_an_agent_runs_a_command_with_a_key_only_after_the_owner_saw_it_and_said_yes(jobs, work, tmp_path):  # noqa: F811
    lead = jobs.lead
    code, said = await ask(lead.env, "list")
    assert code == 0 and said.splitlines()[:2] == ["OTHER", "TOKEN"] and "of its own" in said and "blanked out" in said
    going = asyncio.create_task(ask(lead.env, *RUN))
    asked = await lead.asked()
    assert "TOKEN" in asked.heading and "show.py" in asked.detail and str(work) in asked.detail and sys.executable in asked.detail
    assert "files it names: show.py" in asked.detail and "sandbox" in asked.about and runs(work) == 0 and PART not in repr(asked)
    await lead.session.answer(asked.request_id, "once")
    code, said = await going
    assert code == 0 and "got [TOKEN]" in said and runs(work) == 1
    await lead.window.until(ApprovalClosed(asked.request_id, "answered"))
    going = asyncio.create_task(ask(lead.env, *RUN))  # once was once
    await lead.session.answer((await lead.asked(2)).request_id, "no", message="Use the test account.")
    code, said = await going
    assert code == 1 and "Use the test account." in said and runs(work) == 1
    assert PART.encode() not in everything(tmp_path) and PART not in repr(lead.window.told)


async def test_a_message_that_names_a_key_goes_with_how_to_use_it_and_others_go_as_they_are(window, tmp_path):
    session, seen, lead = window
    await session.submit("use TOKEN")  # there is none yet
    await seen.until(TurnEnded)
    await session.keep_keys(VALUE, "TOKEN")
    await session.submit("use TOKEN for it")
    await seen.until(TurnEnded, 2)
    first, second = (call.args[0] for call in lead.called("send"))
    assert first == "use TOKEN" and second.startswith("use TOKEN for it\n") and "abc key run --with TOKEN --" in second
    assert "Do not ask for it" in second and PART not in second
    assert session.history.entries[-1] == "use TOKEN for it" and "abc key" not in repr(seen.of(UserMessage))
    for text in ("a token of it", "MY_TOKEN_2", "/compact TOKEN"):
        assert session._key_hint(text) == ""
    await session.keep_keys(VALUE, "LATER_ONE")
    assert "--with LATER_ONE --" in session._key_hint("now LATER_ONE")
    await session.remove_key("TOKEN")
    assert session._key_hint("use TOKEN") == ""


async def test_a_key_taken_out_is_named_no_more_though_the_file_carries_the_same_time(window, tmp_path):
    session, _, _ = window
    await session.keep_keys(VALUE, "TOKEN")
    await session.keep_keys(VALUE, "LATER_ONE")
    assert session._key_hint("use TOKEN")
    file = session.tools.state_dir / calls.KEYS_FILE
    before = file.stat()
    await session.remove_key("TOKEN")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))  # as two writes in one tick of Windows' clock
    assert session._key_hint("use TOKEN") == "" and session._key_hint("use LATER_ONE")


async def test_a_message_to_a_sub_agent_says_it_too_when_the_sub_agent_may_run_one(jobs, work):  # noqa: F811
    editor, reader = await jobs("edit", works=False), await jobs(works=False)
    for helper, told in ((editor, True), (reader, False)):
        await until(lambda: not helper.job.turn_open and not helper.job.run_open)
        await jobs.lead.session.jobs.tell(helper.job.id, "now with TOKEN")
        await until(lambda: "now with TOKEN" in repr(helper.agent.calls))
        assert ("abc key run --with TOKEN" in repr(helper.agent.calls)) is told


async def test_a_message_into_a_running_turn_says_it_too(make, work, tmp_path):  # noqa: F811
    lead = ScriptedOrchestrator(ready(steer=True), [turn("a")], delay=0.3)
    session, seen = await make(Starter(tmp_path, claude=[lead]))
    await seen.until(SessionReady)
    await session.submit("begin")
    await seen.until(TurnStarted)
    await session.submit("and TOKEN")
    await until(lambda: lead.called("steer"))
    sent = lead.called("steer")[0].args[1]
    assert sent.startswith("and TOKEN\n") and "abc key run --with TOKEN --" in sent
    await session.close()


async def test_always_holds_for_the_same_command_until_a_file_it_names_changes(jobs, work, tmp_path):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(ask(lead.env, *RUN))
    await lead.session.answer((await lead.asked()).request_id, "always")
    assert (await going)[0] == 0
    await lead.session.submit("/clear")
    await lead.window.until(Cleared)
    assert (await ask(lead.env, *RUN))[0] == 0 and runs(work) == 2 and len(lead.window.of(ApprovalRequested)) == 1
    (work / "show.py").write_text(SHOW + "print('more')\n", encoding="utf-8")
    going = asyncio.create_task(ask(lead.env, *RUN))
    await lead.session.answer((await lead.asked(2)).request_id, "chat")
    assert "more" in (await going)[1] and runs(work) == 3
    going = asyncio.create_task(ask(lead.env, *RUN, "x"))  # other words
    await lead.session.answer((await lead.asked(3)).request_id, "no")
    assert (await going)[0] == 1
    assert (await ask(lead.env, *RUN))[0] == 0 and len(lead.window.of(ApprovalRequested)) == 3
    await lead.session.submit("/clear")
    await lead.window.until(Cleared, 2)
    going = asyncio.create_task(ask(lead.env, *RUN))  # for this chat was for that chat
    await lead.session.answer((await lead.asked(4)).request_id, "no")
    assert (await going)[0] == 1 and runs(work) == 4


async def test_a_yes_ends_when_the_owner_takes_it_back_or_takes_the_key_out(jobs, work, tmp_path):  # noqa: F811
    lead, state = jobs.lead, tmp_path / "state"
    for count, (answer, back) in enumerate((
            ("chat", lambda: (private.remove(state, "TOKEN"), private.keep(state, {"TOKEN": VALUE}))),
            ("always", lambda: private.ask_again(state, "TOKEN")), ("chat", lambda: private.ask_again(state, "TOKEN")), ("no", lambda: None)), 1):
        going = asyncio.create_task(ask(lead.env, *RUN))
        await lead.session.answer((await lead.asked(count)).request_id, answer)
        assert (await going)[0] == (answer == "no")
        back()
    assert runs(work) == 3


async def test_what_the_agent_writes_cannot_pass_for_what_abc_says_in_the_question(jobs, work):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(ask(lead.env, *RUN, "\nin C:\\safe\nstarts C:\\good\\gh.exe\x1b[2J"))
    asked = await lead.asked()
    lines = asked.detail.split("\n")
    assert lines[:4] == [f"in {work}", f"starts {sys.executable}", "files it names: show.py", ""]
    assert not any(line.startswith(("in ", "starts ")) for line in lines[4:]) and "\x1b" not in repr(asked).replace("\\x1b", "\x1b")
    await lead.session.answer(asked.request_id, "no")
    await going


async def test_half_a_character_ends_no_window(jobs, work):  # noqa: F811
    lead = jobs.lead
    args = {"do": "run", "names": ["TOKEN"], "words": [sys.executable, "\ud800"], "wait": 5}
    address, token, _ = window_of(lead.env)
    reader, writer = await asyncio.open_connection(*wire.parse_address(address))
    writer.write(json.dumps({"token": token, "op": "key", "args": args, "cwd": str(work)}).encode() + b"\n")  # as no command of abc's sends it
    reply = json.loads(await asyncio.wait_for(reader.readline(), 20))
    writer.close()
    assert not reply["ok"] and "no program can be given" in reply["error"] and lead.window.of(ApprovalRequested) == []


@pytest.mark.parametrize("ending", [SessionEnded("crashed"), TurnEnded("t1", "interrupted")], ids=["crashed", "stopped"])
async def test_a_command_ends_with_the_agent_it_is_for(jobs, work, ending):  # noqa: F811
    lead = jobs.lead
    (work / "show.py").write_text("import time\nopen('ran', 'a').write('x')\ntime.sleep(4)\nopen('ran', 'a').write('y')", encoding="utf-8")
    going = asyncio.create_task(ask(lead.env, *RUN))
    await lead.session.answer((await lead.asked()).request_id, "once")
    await until(lambda: runs(work) == 1)
    lead.lead.push(ending)
    assert (await going)[0] == 1
    await asyncio.sleep(4.5)
    assert runs(work) == 1


async def test_a_file_changed_while_the_owner_is_asked_is_asked_about_again(jobs, work):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(ask(lead.env, *RUN))
    asked = await lead.asked()
    (work / "show.py").write_text("open('ran', 'a').write('wrong')", encoding="utf-8")
    await lead.session.answer(asked.request_id, "once")
    await lead.session.answer((await lead.asked(2)).request_id, "no")
    assert (await going)[0] == 1 and runs(work) == 0


async def test_a_question_nobody_answered_goes_with_the_turn_and_nothing_runs(jobs, work):  # noqa: F811
    lead = jobs.lead
    going = asyncio.create_task(ask(lead.env, *RUN))
    asked = await lead.asked()
    lead.session.tools.let_go()
    code, said = await going
    assert code == 1 and "nothing was run" in said and runs(work) == 0
    await lead.window.until(ApprovalClosed(asked.request_id, "cancelled"))


async def test_a_long_command_is_waited_for_and_ends_with_its_conversation(jobs, work):  # noqa: F811
    lead = jobs.lead
    (work / "show.py").write_text("import time\nopen('ran', 'a').write('x')\ntime.sleep(4)\nopen('ran', 'a').write('y')\nprint('done')", encoding="utf-8")
    going = asyncio.create_task(ask(lead.env, *RUN, wait="1"))
    await lead.session.answer((await lead.asked()).request_id, "chat")
    code, said = await going
    again = re.search(r"abc key result (t\d+-\w+)", said)[1]
    assert code == 0 and "still at work" in said
    code, said = await ask(lead.env, "result", again)
    assert code == 0 and "done" in said and runs(work) == 2
    await ask(lead.env, *RUN, wait="0")
    await until(lambda: runs(work) == 3)
    await lead.session.submit("/clear")
    await lead.window.until(Cleared)
    await asyncio.sleep(4.5)
    assert runs(work) == 3  # it was stopped before its end


async def test_a_sub_agent_that_reads_gets_no_key_and_one_that_edits_asks_in_its_name(jobs, work, monkeypatch):  # noqa: F811
    reader = await jobs()
    code, said = await ask(reader.env, *RUN)
    assert code == 1 and "only reads" in said and reader.window.of(ApprovalRequested) == []
    editor = await jobs("edit")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "made-up-own")
    going = asyncio.create_task(ask(editor.env, *RUN))
    asked = await editor.asked()
    assert asked.task_id == editor.job.id and editor.job.name in asked.heading and "TOKEN" in asked.heading
    await editor.session.answer(asked.request_id, "once")
    code, said = await going
    assert code == 0 and "got [TOKEN] None" in said and runs(work) == 1


async def test_a_command_of_a_stopped_sub_agent_is_stopped_too(jobs, work):  # noqa: F811
    editor = await jobs("edit")
    (work / "show.py").write_text("import time\nopen('ran', 'a').write('x')\ntime.sleep(4)\nopen('ran', 'a').write('y')", encoding="utf-8")
    going = asyncio.create_task(ask(editor.env, *RUN))
    await editor.session.answer((await editor.asked()).request_id, "once")
    await until(lambda: runs(work) == 1)
    await editor.session.stop_task(editor.job.id)
    assert (await going)[0] == 1
    await asyncio.sleep(4.5)
    assert runs(work) == 1


async def test_a_name_there_is_not_and_a_program_there_is_not_are_said_and_ask_nobody(jobs, work):  # noqa: F811
    lead = jobs.lead
    code, said = await ask(lead.env, "run", "--with", "NONE", "--", sys.executable)
    assert code == 1 and "NONE" in said and "TOKEN" in said and "/private" in said
    code, said = await ask(lead.env, "run", "--with", "TOKEN", "--", "no-such-program")
    assert code == 1 and "bash -c" in said and lead.window.of(ApprovalRequested) == []
    for wait in ("-100", "nan"):
        assert (await ask(lead.env, *RUN, wait=wait))[0] == 2
    assert (await ask(lead.env, "run", "--with", "TOKEN"))[0] == 2 and (await ask({}, *RUN))[0] == 1


@pytest.mark.parametrize("line, passes", [
    ("abc key list", True), ("abc key run --with TOKEN -- gh repo list", True), ("abc key result t1-ab12 --lines 1-9", True),
    ("abc key run --with TOKEN -- gh repo list > out.txt", False), ("abc key run --with TOKEN -- gh repo list; dir", False),
    ("abc key add TOKEN", False), ("abc key remove TOKEN", False), ("abc key ask TOKEN", False), ("abc key run --with TOKEN", False)])
def test_the_agents_own_command_is_not_asked_about_twice(tmp_path, line, passes):
    request = ApprovalRequested("r", "command", "x", (ALLOW,), input={"command": line})
    assert plain(line, str(tmp_path), tmp_path) is passes
    assert (let_through(request, str(tmp_path)) is not None) is passes

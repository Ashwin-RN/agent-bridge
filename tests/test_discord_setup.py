"""How Discord is turned on for abc and off again, and what of it the window and the other programs get. Discord is played
on this machine (`played_discord.py`), on a loop of its own."""

import asyncio
import contextlib
import json
import os
import sys
import threading
import time

import pytest

from agent_bridge.backends import keyed
from agent_bridge.chat import cli, remote, window
from agent_bridge.chat.contract import Activity, OrchestratorError, TurnEnded, TurnStarted
from agent_bridge.chat.discord import phone as phone_mod, setup, wire
from agent_bridge.chat.history import History
from agent_bridge.chat.scripted import ScriptedOrchestrator
from agent_bridge.chat.session import Session
from agent_bridge.chat.settings import Settings, default_settings_path, load_settings
from agent_bridge.nesting import DISCORD_TOKEN_ENV
from agent_bridge.stream_events import StreamEvent
from played_discord import CHANNEL, OWNER, TOKEN, PlayedDiscord
from test_window import READY, STAND_IN, Starter


@contextlib.contextmanager
def played(monkeypatch, **how):
    """Discord on a thread of its own, and abc led to it."""
    discord, loop, up = PlayedDiscord(**how), asyncio.new_event_loop(), threading.Event()

    async def open_it():
        await discord.__aenter__()
        up.set()

    async def close_it():
        await discord.__aexit__()
        left = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)

    def run():
        loop.create_task(open_it())
        loop.run_forever()
        loop.run_until_complete(close_it())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert up.wait(5)
    monkeypatch.setattr(wire, "API", discord.api)
    monkeypatch.setattr(wire, "GATEWAY", discord.gateway)
    monkeypatch.setattr(wire, "BACK_OFF", 0.02)
    try:
        yield discord
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)


@pytest.fixture(autouse=True)
def own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv(DISCORD_TOKEN_ENV, raising=False)


def test_on_finds_the_owner_writes_to_them_and_off_forgets_them(monkeypatch, capsys):
    monkeypatch.setenv(DISCORD_TOKEN_ENV, TOKEN)
    asked = []
    with played(monkeypatch) as discord:
        monkeypatch.setattr("builtins.input", lambda words: asked.append((words, len(discord.messages))) or "y")
        assert cli.main(["discord", "on"]) == 0
    assert asked == [(setup.ASK.format(owner="the-owner"), 1)]  # the test message is there by then
    assert load_settings(default_settings_path()).discord_user == OWNER
    hello = next(iter(discord.messages.values()))
    assert hello["channel_id"] == CHANNEL and hello["allowed_mentions"] == {"users": [OWNER]}
    said = capsys.readouterr()
    assert "the-owner" in said.out and TOKEN not in said.out + said.err
    assert cli.main(["discord", "off"]) == 0
    assert load_settings(default_settings_path()).discord_user is None


@pytest.mark.parametrize("how, token, word", [
    ({"servers": 0}, TOKEN, setup.NO_SERVER), ({"servers": 2}, TOKEN, "server 0, server 1"),
    ({}, "another-key", "token"), ({}, "", DISCORD_TOKEN_ENV)])
def test_on_says_what_is_missing_and_turns_nothing_on(monkeypatch, capsys, how, token, word):
    monkeypatch.setenv(DISCORD_TOKEN_ENV, token)
    with played(monkeypatch, **how) as discord:
        assert cli.main(["discord", "on"]) == 1
    assert word in capsys.readouterr().err and not discord.messages
    assert load_settings(default_settings_path()).discord_user is None


@pytest.mark.parametrize("said", ["", "n", None])
def test_on_turns_nothing_on_for_an_account_that_is_not_theirs(monkeypatch, capsys, said):
    def answer(_):
        if said is None:
            raise EOFError  # nobody is there to answer
        return said

    monkeypatch.setenv(DISCORD_TOKEN_ENV, TOKEN)
    monkeypatch.setattr("builtins.input", answer)
    with played(monkeypatch, owner="100000000000000009"):
        assert cli.main(["discord", "on"]) == 1
    assert setup.NOT_YOU in capsys.readouterr().err and load_settings(default_settings_path()).discord_user is None


def test_on_does_not_take_the_one_server_it_was_told_of_for_the_only_one(monkeypatch, capsys):
    monkeypatch.setenv(DISCORD_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(setup, "LOOK", 0.5)
    with played(monkeypatch, servers=2) as discord:
        discord.untold = 1
        assert cli.main(["discord", "on"]) == 1
    assert setup.NOT_ALL in capsys.readouterr().err and not discord.messages


def test_a_look_changes_nothing(monkeypatch, capsys):
    monkeypatch.setenv(DISCORD_TOKEN_ENV, TOKEN)
    with played(monkeypatch) as discord:
        assert cli.main(["discord"]) == 0
    assert setup.IS_OFF in capsys.readouterr().out and not discord.messages and not default_settings_path().exists()


def test_a_message_that_begins_with_the_word_is_a_message(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_window", lambda args, token: seen.append(args.message) or 0)
    cli.main(["discord is slow today"])
    assert seen == ["discord is slow today"]


@pytest.mark.parametrize("token, user, why", [(TOKEN, OWNER, None), (TOKEN, None, "abc discord on"), ("", OWNER, DISCORD_TOKEN_ENV)])
def test_rc_says_what_is_missing_and_no_program_is_given_the_key(monkeypatch, capsys, token, user, why):
    monkeypatch.setenv(DISCORD_TOKEN_ENV, token)
    seen = []

    def run(self):
        assert DISCORD_TOKEN_ENV not in os.environ
        if user:
            load_settings(default_settings_path()).save(("discord_user",), user)  # set up once the window was open
        try:
            asyncio.run(self.session.remote.turn("off", folder=".", working=lambda: False))
        except OrchestratorError as exc:
            seen.append(str(exc))
        try:
            seen.append(self.session.remote._make(folder=".", name="", working=lambda: False))
        except OrchestratorError as exc:
            seen.append(str(exc))
        return 0

    monkeypatch.setattr(window, "program", lambda: [sys.executable])
    monkeypatch.setattr(window.Window, "run", run)
    assert cli.main([]) == 0
    off, got = seen
    if why is None:  # and it is that owner's no longer than Discord is on for them
        assert got.allowed()
        right = default_settings_path().read_bytes()
        default_settings_path().write_bytes(right[:-5])  # being edited by hand
        assert got.allowed()
        default_settings_path().write_bytes(right)
        assert cli.main(["discord", "off"]) == 0
        assert not got.allowed()
    assert off == remote.IS_OFF and (isinstance(got, phone_mod.Phone) if why is None else why in got)
    assert "iscord" not in capsys.readouterr().err  # a start says nothing of it


def test_no_job_of_the_bridges_is_given_the_key():
    assert keyed.without_keys({DISCORD_TOKEN_ENV: TOKEN, "PATH": "x"}) == {"PATH": "x"}


@pytest.mark.parametrize("value", [123456789012345678, "me", "", ["1"]])
def test_a_user_that_is_no_id_is_left_out(value):
    path = default_settings_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"discord_user": value, "theme": "dark"}), encoding="utf-8")
    saved = load_settings(path)
    assert saved.discord_user is None and saved.theme == "dark" and "discord_user" in saved.problem


@pytest.mark.parametrize("hangs", [False, True])
def test_a_chat_goes_on_the_phone_from_the_window_and_off_at_its_end(tmp_path, monkeypatch, hangs):
    """The real `window.Window` with a stand-in for its program: a turn asked for in the window is on the phone too, and the
    end waits for no answer of Discord's for long."""
    program = tmp_path / "window.py"
    program.write_text(STAND_IN + 'until("SessionReady")\nsay(1, "submit", text="/rc")\nuntil("Notice")\nuntil("Notice")\n'
                       'say(2, "submit", text="build it")\nuntil("TurnEnded")\nimport time; time.sleep(1.0)\n', encoding="utf-8")
    monkeypatch.setattr(window, "program", lambda: [sys.executable, str(program), str(tmp_path / "heard")])
    monkeypatch.setattr(phone_mod, "CLOSE_WAIT", 0.3 if hangs else 4.5)
    agent = ScriptedOrchestrator(READY, [[TurnStarted("t"), Activity(StreamEvent("message", text="Built.")), TurnEnded("t")]])
    session = Session(Starter(str(tmp_path), agent), "claude", Settings(path=None), History(None), tmp_path / "state")
    session.remote = remote.Remote(session, lambda **chat: phone_mod.Phone(
        session, wire.Discord(TOKEN), OWNER, tmp_path / "state", **chat))
    with played(monkeypatch) as discord:
        if hangs:
            discord.hangs_on = "Built."
        began = time.monotonic()
        assert window.Window(session).run() == 0
        assert time.monotonic() - began < 8
    assert any("Built." in str(body) for _, _, body in discord.asked)
    left = json.loads((tmp_path / "state" / "chat" / phone_mod.FILE_NAME).read_text())
    assert bool(left) is hangs and (hangs or not discord.threads)  # what could not go is noted for the next time


def test_this_pc_is_given_a_name_that_its_next_chat_there_has(monkeypatch, capsys):
    load_settings(default_settings_path()).save(("discord_user",), OWNER)
    assert cli.main(["discord", "name"]) == 0 and capsys.readouterr().out.strip() == setup.UNNAMED
    assert cli.main(["discord", "name", " my  study "]) == 0 and '"my study"' in capsys.readouterr().out
    for bad in ("x" * 60, " "):
        assert cli.main(["discord", "name", bad]) == 1 and setup.BAD_NAME in capsys.readouterr().err
    made = []
    monkeypatch.setenv(DISCORD_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(window, "program", lambda: [sys.executable])
    monkeypatch.setattr(window.Window, "run", lambda self: made.append(
        self.session.remote._make(folder="work", name="login", working=lambda: False)) or 0)
    assert cli.main([]) == 0
    assert made[0]._called() == "my study · login"

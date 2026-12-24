"""`abc discord`: whether abc can be reached from the phone, and the switch for it."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from agent_bridge.chat.discord.wire import Discord, Refused
from agent_bridge.chat.settings import default_settings_path, load_settings
from agent_bridge.nesting import DISCORD_TOKEN_ENV

LOOK = 15.0  # seconds in which Discord tells of the bot's servers

HELP = f"""abc discord       checks that abc can reach you on Discord, and says whether it is on
abc discord on    finds your server, sends you a test message and turns it on
abc discord off   turns it off
abc discord name NAME   what to call this PC there: with several, the threads of each begin with its name

No chat is on Discord by itself: /rc in abc's window puts that chat there, in a thread of its own, and /rc off, /clear
or closing the window takes it off and deletes the thread.

It needs a Discord bot of your own, its key in the Windows variable {DISCORD_TOKEN_ENV}, and the bot invited to a
server that only you are in. The steps are in docs/install.md, "From your phone"."""
NO_TOKEN = (f"{DISCORD_TOKEN_ENV} is not set in this terminal. Set it under \"Edit environment variables for your account\", "
            "then open a new terminal.")
NO_SERVER = "The bot is in no server yet: open its invite link and pick your server."
MANY = "The bot is in {n} servers ({names}). Remove it from all but your own, then try again."
NOT_ALL = "Discord did not tell of each server the bot is in. Try again in a minute."
FOUND = "The bot {bot} is in the server \"{server}\", which belongs to {owner} ({id})."
OTHERS = "{n} other people or bots are in that server too: whoever is in it can read what abc writes there."
ASK = "I sent {owner} a test message there. Did it reach you, on your own account? abc does what that account writes. [y/N] "
NOT_YOU = "Nothing was turned on. The server has to be one that you made yourself, with the account you use on the phone."
ON = "On. abc listens to {owner} alone. Type /rc in a chat to have it on your phone, and /rc off to take it off again."
IS_ON = "Discord is on for abc, for {id}."
IS_OFF = "Discord is off for abc. abc discord on turns it on."
OTHER_OWNER = "abc listens to {id}, who is not that server's owner: abc discord on sets it anew."
NOW_OFF = "Off. A chat that is there now goes from there within a few seconds. The bot and its key are as they were."
NAMED = "This PC is called \"{name}\" on Discord: the threads of its chats begin with that."
BAD_NAME = "A name has 1 to 30 characters."
UNNAMED = "This PC has no name on Discord. With several PCs, abc discord name NAME tells their chats apart."
HELLO = "abc can reach you here."


def run(words: list[str], token: str) -> int:
    if words[:1] in (["-h"], ["--help"]):
        print(HELP)
        return 0
    saved = load_settings(default_settings_path())
    if words == ["off"]:
        if problem := saved.save(("discord_user",), None):
            print(problem, file=sys.stderr)
            return 1
        print(NOW_OFF)
        return 0
    if words[:1] == ["name"]:
        try:
            problem = saved.save(("discord_name",), " ".join(words[1].split())) if words[1:] else None
        except ValueError:
            problem = BAD_NAME
        if problem:
            print(problem, file=sys.stderr)
            return 1
        print(NAMED.format(name=saved.discord_name) if saved.discord_name else UNNAMED)
        return 0
    if not words:
        print(IS_ON.format(id=saved.discord_user) if saved.discord_user else IS_OFF)
    try:
        if not token:
            raise Refused(NO_TOKEN)
        owner = asyncio.run(_look(Discord(token), greet=words == ["on"]))
    except (Refused, OSError) as exc:
        print(exc if isinstance(exc, Refused) else "Discord cannot be reached.", file=sys.stderr)
        return 1
    if words != ["on"]:
        if saved.discord_user and saved.discord_user != owner["id"]:
            print(OTHER_OWNER.format(id=saved.discord_user))
        return 0
    try:
        yes = input(ASK.format(owner=owner["username"])).strip().lower() in ("y", "yes")
    except EOFError:
        yes = False
    problem = saved.save(("discord_user",), owner["id"]) if yes else NOT_YOU
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(ON.format(owner=owner["username"]))
    return 0


async def _look(wire: Discord, *, greet: bool) -> dict[str, Any]:
    """The owner of the one server the bot is in, who gets a test message when `greet`."""
    bot, servers = await _servers(wire)
    if len(servers) != 1:
        raise Refused(MANY.format(n=len(servers), names=", ".join(s["name"] for s in servers)) if servers else NO_SERVER)
    server = servers[0]
    owner: dict[str, Any] = await wire.request("GET", f"/users/{server['owner_id']}")
    print(FOUND.format(bot=bot, server=server["name"], owner=owner["username"], id=owner["id"]))
    if (others := int(server.get("member_count") or 2) - 2) > 0:
        print(OTHERS.format(n=others))
    if greet:
        channel = min((c for c in server["channels"] if c["type"] == 0), key=lambda c: c.get("position", 0), default=None)
        if channel is None:
            raise Refused("That server has no text channel.")
        await wire.request("POST", f"/channels/{channel['id']}/messages", {
            "content": f"<@{owner['id']}> {HELLO}", "allowed_mentions": {"users": [owner["id"]]}})
    return owner


async def _servers(wire: Discord) -> tuple[str, list[dict[str, Any]]]:
    """The bot's name, and each server it is in."""
    bot, wanted, found = "", 0, []
    events = wire.events()
    try:
        async with asyncio.timeout(LOOK):
            async for name, data in events:
                if name == "READY":
                    bot, wanted = data["user"]["username"], len(data["guilds"])
                elif name == "GUILD_CREATE":
                    found.append(data)
                if bot and len(found) >= wanted:
                    break
    except TimeoutError:
        raise Refused(NOT_ALL if bot else "Discord did not answer.") from None
    finally:
        await events.aclose()
    return bot, found

"""abc from the phone: a chat whose window is open, in a thread of the owner's own Discord server, from `/rc` in that
window until `/rc off` (`chat/remote.py`).

`wire.py` is the connection, `phone.py` the conversation's second client beside the window, `words.py` what may go out
and how it is cut, `setup.py` the command `abc discord`. Off unless the bot's token is in `nesting.DISCORD_TOKEN_ENV` and
the owner's Discord user ID is saved (`abc discord on`); nothing here is imported until the first `/rc`."""

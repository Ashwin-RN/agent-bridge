"""The owner's MCP servers and keys for every agent of abc's window (docs/abc.md, "MCP servers" and "Keys").

An MCP server is a program or an online service that gives an agent tools. The owner is the person who uses abc; a lead
is the agent they talk to.

- `servers.py`: abc's list of servers, the tools the owner always allows, and what a lead is told of them.
- `keys.py`: the servers' keys in Windows' encrypted store, signing in, and keeping a sign-in fresh.
- `calls.py`: the window's side: it connects to the servers, asks the owner before a call, and makes it.
- `command.py`: `abc tool`, which a lead runs in its shell; it only talks to the window.
- `owner.py`: `abc mcp`, which the owner runs in a terminal to add, sign in to and remove servers.
- `private.py`: the owner's own keys for commands: the store, the run of a program with one, and blanking it out of the result.
- `key_command.py`: `abc key`, for a lead and for the owner.
"""

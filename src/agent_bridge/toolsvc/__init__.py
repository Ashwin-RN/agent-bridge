"""abc's local tool service: `inspect` and `recall` on an MCP server of its own (`server.py`), a trial that is off
unless a route is given it.

The model gets only what it needs to judge: the part of a file it asked for, several looks in one call, and the
whole of a long command output that abc's hooks kept (`chat/big_results.py`), by `recall`. Both tools only look, and
stay inside the session's project folder (`gate.py`).
"""

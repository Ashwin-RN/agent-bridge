"""abc's local tool service: `inspect`, `recall`, `execute` and `batch` on an MCP server of its own (`server.py`).

The model gets only what it needs to judge: the part of a file it asked for, several looks or commands in one call,
and a long command output shortened with the whole kept for `recall`. The read-only tools stay inside the
session's project folder (`gate.py`); a command runs only with the CLI's own approval.
"""

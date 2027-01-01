"""abc's own sub-agents: `abc agent start|models|list|read|tell|stop|take|undo`, run by abc itself on a live connection.

A lead agent in an abc window runs `abc agent ...` in its shell. The command (`client.py`) talks to a small server in
the window's own process (`server.py`) over loopback TCP with a token of that window; the server hands each request to
the `AgentManager` (`manager.py`), which runs the job on an `Orchestrator` of its own, as the window runs the lead, and
turns that orchestrator's events into the window's own (`TaskUpdated`, `TaskActivity`, `TaskAnswer`, contract rule 14).

- `wire.py`: the variables, the limits and the one-line JSON exchange both ends share. Standard library only.
- `client.py`: the command. Imports nothing heavy, so it starts fast in a model's shell.
- `server.py`: the window's end: loopback only, a random token per window, bounded requests.
- `manager.py`: the window's jobs: starting, following, messaging, resting idle sessions, stopping.
- `copies.py`: a job's separate Git worktree and the patches taken from it.
- `job.py`: one job's state. `replies.py`: the command's words.
- `choose.py`: which model takes a job (`pick.py` and the plans' last readings; `paid.py` stands in front).
- `scope.py`: the files a job is given, counted without any model, and how to split a load that is too big.
- `reads.py`: how much of the files it was given a job really had before it, from its tools' outputs.
- `routes.py`: how a job runs on each route (its permission mode and flags) and its session's options.

This file imports nothing: importing the client
must stay cheap.
"""

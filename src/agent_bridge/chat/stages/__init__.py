"""A folder's work in stages: `abc.md` at its top lists them, and abc goes through them in order.

`plan.py` reads the map and each stage's contract, `state.py` keeps how far a run came and what the owner agreed to, `runner.py`
goes through the stages, `hosts.py` shows a run in the window (`/run`) or in a terminal (`abc run`). A stage of an agent is a job of the window's `AgentManager`."""

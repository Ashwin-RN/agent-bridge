## Subagents on other CLIs (`agent-bridge` MCP)

The `agent-bridge` MCP server delegates work to the other coding CLIs on this machine. Five tools: `run`, `jobs`, `cancel`, `usage`, `backends`.

- Give `run` a `kind` and a `size`, and no `backend` or `model` unless the user named one: the bridge picks a model that is good enough and has quota left.
- Before several jobs at once, or unattended edits (`mode="edit"`, `worktree=True` on `codex` or `claude`), load the `bridge-routing` skill.
- Before many jobs at once, call `usage(quota=True)` to see whether the plans can take them.
- Pass `cwd` on new jobs; leave it out on `resume_from` (`relocate_cwd=True` moves a session on purpose).
- In a host that shows each `run` as its own task row (such as Claude Code), start no wrapper agent and do not poll. Otherwise collect the job using the `next` call in its receipt.
- The bridge never commits, pushes or merges: inspect `worktree_path` and bring a job's work over yourself.

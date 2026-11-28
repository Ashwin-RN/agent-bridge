## Subagents on other CLIs (`agent-bridge` MCP)

The `agent-bridge` MCP server delegates work to the other coding CLIs on this machine. Five tools: `run`, `jobs`, `cancel`, `usage`, `backends`.

- For pool/model choice, multi-job fan-out, or unattended edits (`mode="edit"`, `worktree=True` on `codex` or `claude`), load the `bridge-routing` skill first.
- Before substantial fan-out, call `usage(quota=True)` and route by `quota.order` (give pools with `priority: "use_before_reset"` every job they can do; avoid routine fan-out on `agy_claude_gpt`, which drains fast).
- Pass `cwd` on new jobs; leave it out on `resume_from` (`relocate_cwd=True` moves a session on purpose).
- In a host that shows each `run` as its own task row (such as Claude Code), start no wrapper agent and do not poll. Otherwise collect the job using the `next` call in its receipt.
- The bridge never commits, pushes or merges: inspect `worktree_path` and bring a job's work over yourself.

# agent-bridge: rules for agents

## The bar for the whole build

This holds for every part of the build, not one step. The aim is to be the best, not passable; it is reached over a few iterations.

- **Fast:** as fast as any other harness, or faster.
- **Functional:** more capable than any other CLI integration, on every route and model the build supports.
- **Open-ended:** adding or removing a model or a route is easy.
- **Safe to host:** nothing leaves the local repo. A cloud model's provider sees what it sees, its own traces included, but the build adds no tracing or telemetry of its own and sends nothing anywhere else.
- **Easy to install:** anyone can download it and set it up easily.
- **One roof:** jobs and sub-agents can be compared directly, with windows that open on each, and everything else planned, all in one app.
- **One repo:** the whole thing ends as one repository and one folder, named `agent-bridge`. abc (Agent Bridge Console) is the main product; the MCP server is its lite version, the same thing used from inside another CLI. Docs and naming lead with abc. The Efficiency phase's branch (`eff`, in its own worktree) is folded into main at the end of phase F, on the owner's word; no further long-lived worktrees or side repos are added.
- **Light on tokens:** on the same work, with the same model and effort and with no loss of capability, abc sends 75% fewer tokens than the agent's own CLI and uses at least 60% less of each plan's usage limits, aiming for 75% there too in the end. For the limits a cached token counts for what it costs, not as a full one. Being built: this is the Efficiency phase, which covers tools and MCP, skills, memory, system prompts and what is sent each turn, measured against a baseline taken first (`scripts/efficiency/`). The targets are not met yet. On the last round measured (step 4), over the baseline's tasks, abc sent about a fifth fewer tokens than Claude Code by itself and 3% fewer than Codex by itself, at 17% to 18% less list price on both; on agy it is level with agy by itself (`docs/verification-log.md`). The direction after phase F is one gateway: tools, MCP servers and skills behind one lookup, not piecemeal cuts to a CLI's start. Choosing smaller models comes after it and does not count towards these targets.
- **Clean-up once that is complete:** the big tool results abc stores outside the conversation are all kept while the design is being built and tested. Before it counts as done, delete them and set how long abc keeps new ones. The usage figures (counts only, no content) stay, so that abc can go on being improved.

## Prod craft

- **Targeted check:** `uv run pytest tests/<file> -k <name>`. **Full check:** `uv run pytest` (35 to 55 minutes, no quota; run nothing beside it, the speed tests are sensitive to load).
- **Live bridge:** a checkout that a host has registered is running code. Build code or dependency changes in a Git worktree with its own `uv sync`; leave the registered checkout's `.venv` alone.
- **Throwaway state:** any bridge you start by hand gets `AGENT_BRIDGE_STATE_DIR` set to a temp folder. New code changes `~/.agent-bridge/bridge.db` the first time it opens it.
- **Tests start no real CLI:** point `agy_bin`, `codex_bin` and `claude_bin` at a path that does not exist, and play the one under test with a stand-in script.
- **Live checks:** `scripts/live-checks/` runs the real CLIs in a temp state folder and spends a little quota. Run by hand before a release or after a change to a runner, the tool surface or the task rows; its README lists the commands.
- **Schema:** a table change ships as its own migration, add first and tighten later, applied to the live database only on the owner's yes.
- **Proof:** one test per new behaviour, shown red by breaking that behaviour on purpose.
- **Tests of processes:** a test runs a process and checks what comes out of it: what the user sees, what is sent, what is written. No test whose whole content is that a constant equals a literal (a default model, a version, a colour); a value the code holds is read from the code. The tests that exist are to be reworked to this, the pointless ones dropped, each list on the owner's yes.
- **Commits:** the plain message only, in the style of `git log`.
- **Ask first, each time:**
  - `git push` in any form, `gh pr create`, `gh pr merge`
  - any write under `~/.agent-bridge/`
  - `claude mcp`, `codex mcp` or `agy mcp` with `add` or `remove`
  - edits to `~/.codex/config.toml`, `~/.claude.json`, `~/.gemini/config/mcp_config.json` or `~/.gemini/antigravity-cli/settings.json`

# agent-bridge: rules for agents

## The bar for the whole build

This holds for every part of the build, not one step. The aim is to be the best, not passable; it is reached over a few iterations.

- **Fast:** as fast as any other harness, or faster.
- **Functional:** more capable than any other CLI integration, on every route and model the build supports.
- **Open-ended:** adding or removing a model or a route is easy.
- **Safe to host:** nothing leaves the local repo. A cloud model's provider sees what it sees, its own traces included, but the build adds no tracing or telemetry of its own and sends nothing anywhere else, except a chat the owner puts on Discord with `/rc`.
- **Easy to install:** anyone can download it and set it up easily.
- **One roof:** jobs and sub-agents can be compared directly, with windows that open on each, and everything else planned, all in one app.
- **One repo:** the whole thing is one repository and one folder, named `agent-bridge`. abc (Agent Base Console) is the main product; the MCP server is its lite version, the same thing used from inside another CLI. Docs and naming lead with abc. No long-lived worktrees or side repos are added.
- **Light on tokens:** two targets, both counting helpers and both at equal quality. With the same model and effort, abc costs 30% less in total than the agent's own CLI on long work. With abc choosing the model and effort, 60% less. The cost is that of the whole job, all its steps and what the model writes included; a cached token counts for what it costs, not as a full one. Measured against a baseline (`scripts/efficiency/`), with the figures of each round in `docs/verification-log.md`. The targets are not met. The main way there is the right model and level for each job; tools, MCP servers and skills stay behind one lookup, and there are no piecemeal cuts to a CLI's start.
- **Stored results:** abc deletes the big tool results it stores outside the conversation after 30 days. The usage figures (counts only, no content) stay, so that abc can go on being improved.

## Prod craft

- **While you work:** `uv run pytest tests/<file> -k <name>`. **Each finished change:** `uv run python scripts/check.py` (a minute or two; `--base <branch>` if it goes elsewhere than `main`). **Before main:** the same with `--full`, every test in 15 to 25 minutes, no quota; run nothing beside it, the speed tests are sensitive to load. Only its `PASSED` counts, and only for the files it names. Do not pipe it: a pipe hides its exit code.
- **Live bridge:** a checkout that a host has registered is running code. Build code or dependency changes in a Git worktree with its own `uv sync`; leave the registered checkout's `.venv` alone.
- **Throwaway state:** any bridge you start by hand gets `AGENT_BRIDGE_STATE_DIR` set to a temp folder. New code changes `~/.agent-bridge/bridge.db` the first time it opens it.
- **Tests start no real CLI:** point `agy_bin`, `codex_bin` and `claude_bin` at a path that does not exist, and play the one under test with a stand-in script.
- **Live checks:** `scripts/live-checks/` runs the real CLIs in a temp state folder and spends a little quota. Run by hand before a release or after a change to a runner, the tool surface or the task rows; its README lists the commands.
- **Schema:** a table change ships as its own migration, add first and tighten later, applied to the live database only on the owner's yes.
- **Proof:** one test per new behaviour, shown red by breaking that behaviour on purpose.
- **Tests of processes:** a test runs a process and checks what comes out of it: what the user sees, what is sent, what is written. No test whose whole content is that a constant equals a literal (a default model, a version, a colour); a value the code holds is read from the code. The tests that exist are to be reworked to this, the pointless ones dropped, each list on the owner's yes.
- **Docs:** a change to what a user or a developer sees changes its doc in the same commit. Before a batch is pushed, the docs on the parts it touched are read once against the code, and what is no longer true is corrected.
- **Commits:** the plain message only, in the style of `git log`.
- **Ask first, each time:**
  - `git push` in any form, `gh pr create`, `gh pr merge`
  - any write under `~/.agent-bridge/`
  - `claude mcp`, `codex mcp` or `agy mcp` with `add` or `remove`
  - edits to `~/.codex/config.toml`, `~/.claude.json`, `~/.gemini/config/mcp_config.json` or `~/.gemini/antigravity-cli/settings.json`

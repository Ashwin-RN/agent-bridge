# Live checks

`uv run pytest` starts no real CLI. These scripts do: they run this checkout's bridge against the real `codex`, `agy` and `claude` CLIs, so they spend a little quota and need each CLI installed and signed in. Run them by hand before a release or after a change to a runner, the tool surface or the task rows.

Each one starts the bridge with `AGENT_BRIDGE_STATE_DIR` set to a new temp folder, so the real `~/.agent-bridge` is never read or written. Each prints `PASS` or `FAIL` and exits 1 on a failure.

Run from the checkout:

| Command | What it proves | Spends |
|---|---|---|
| `uv run python scripts/live-checks/smoke_backends.py` | One read-only job on each backend completes and its reply is the word in a note file. Name backends to run fewer: `smoke_backends.py codex neon`. | A tiny job on Codex (effort low), Gemini Flash and Claude Haiku |
| `uv run python scripts/live-checks/smoke_resume.py` | A second turn with `resume_from` on each backend keeps the session and recalls a word from the first turn. Name backends to run fewer. | Two tiny jobs on Codex (effort low), Gemini Flash and Claude Haiku |
| `uv run python scripts/live-checks/smoke_review.py` | Codex's own review of an uncommitted change, through `run` with `review`, completes and names the changed line. | A small Codex review at effort low |
| `uv run python scripts/live-checks/task_rows_claude_code.py` | Claude Code is given a bridge job as a background task: the bridge answers `run` with a task, Claude Code polls it with `tasks/get`, and the result reaches the model. Prints the client name seen on the wire. | A short Claude Haiku session and one tiny Codex job |
| `uv run python scripts/live-checks/chat_claude_session.py` | The chat orchestrator drives one real Claude Code session: two turns with an approval allowed always and one denied, a mode, model and effort switch, a context refresh, a background task stopped with `stop_task`, an interrupt with an approval open, and a reply after it. `--wire <file>` keeps every JSON line. Loads no MCP server. | A short Claude Haiku session at effort low |
| `uv run python scripts/live-checks/chat_codex_session.py` | The chat orchestrator drives one real `codex app-server` session: the handshake and `SessionReady` with the models, one short turn streamed as pieces and ending with its token counts, and a usage refresh after it, in the mode given by `--mode` (the adapter's default when not given), checking that no approval is asked in a mode that never asks. Prints events only, never the wire, the account reply or the environment. `--model` and `--effort` choose the start. The bridge server Codex starts gets a temp state folder, and when the session lists an `agent-bridge` server the check proves it by finding the bridge's database there; `--no-isolate-bridge` lets that server use the real state folder. `--stop` (off by default) also runs a long, harmless command (a Python `time.sleep` with a number found nowhere else) and stops the turn once the command is running: the turn must end `interrupted` with no result made up for the stopped command, no `CallFailed` may come, a following short turn must complete, and a few seconds later no process whose command line holds the number may be left. Needs the `py` launcher. | One tiny Codex turn at effort low; with `--stop`, two more short turns |

`tee.py` copies every line between a host and a stdio server to a log file; `task_rows_claude_code.py` uses it and prints where the log is.

What these do not cover: the task row as drawn in an interactive Claude Code window, hosts other than Claude Code, and Linux or macOS (they have only been run on Windows).

---
name: bridge-routing
description: Use before you delegate work to a subagent through the agent-bridge run tool, to describe the job so that the bridge picks its model, and to brief, collect and cancel it.
---

# Bridge routing

The tools are those of the MCP server named `agent-bridge`. Its own instructions say what each tool does; this adds the choices they leave to you.

## Let the bridge pick

Give `run` a `kind` (look-up, read, edit, writing, build, review, hard) and a `size` (small, normal, large), and no `backend` or `model`: the bridge picks the cheapest model good enough, with what is left of each plan weighed in, and the receipt's `picked` says why. A `review` needs no `kind`. With an `effort`, models are compared at that level.

Name a `backend` or `model` only when the user did, or in these cases:

| Case | What to give |
|---|---|
| A second opinion from another maker | `backend`: one other than the first job's |
| Reading non-private code in bulk, at no cost to a plan | `nvidia`, or `openrouter`. Never private material or secrets: they go to the provider. Rate-limited free tiers, so not for long builds; `backends` lists the models that work |
| `agy_claude_gpt` is `use_before_reset` in `usage(quota=True)` | `agy-claude` or `agy-opus`, for jobs they can do: the bridge holds that pool back even when its week is about to lapse |
| Work that must start from the last turn | `resume_from`, which keeps the backend and model |

## Quota

Before many jobs at once, call `usage(quota=True)` to see whether the plans can take them. The bridge weighs the same figures for each job it picks for, so there is no pool to choose beyond the case above. The pools in the answer: `codex`; `agy_gemini` is `neon`; `agy_claude_gpt` is `agy-claude`, `agy-opus` and `agy-gpt`, which few jobs drain; `claude` is the user's own plan, shared with their sessions. `unread` gives OpenRouter's free requests left today.

`fast=True` on a `codex` job is quicker at about twice the quota. Pass it only when the `codex` entry's `priority` is `use_before_reset`.

## Shape

- Start with one job. Send the same question to several backends only when independent views matter, such as a review whose findings you will act on.
- When the next step needs what a job already read, `resume_from` that job instead of starting a fresh one and briefing it again.

## Edits

- An unattended edit runs on `codex` or `claude` with `mode="edit"` and `worktree=True`. The reply's `worktree_path` and `worktree_branch` say where the work is: inspect the diff there before you use it.
- The bridge never commits, pushes or merges. Bringing the work over is yours to do.

## Brief

- Name the deliverable and its length: "file:line findings, most severe first, under 300 words".
- Each subagent's CLI loads its own global rules file as it always does. Give the task and its context, and leave standing rules out, except any that your instruction files or another skill say to put in a brief: copy those in.
- A `claude` job has no MCP servers. Put anything it needs from a connector into the brief.

## Collect

- When the host turned `run` into a background task, not a receipt with `next`, the host hands you the result when the job ends. Leave it: call no `jobs` to poll, and start no wrapper agent to hold the job.
- With `response_file=True` the reply gives `response_file` (a path), `response_head` and `response_total_chars`. Read only the part of the file you need.
- A `completed` job whose reply lacks the deliverable has not done the work: `resume_from` it and ask for the missing part.
- `cancel` each job whose answer you no longer need, such as the rest once `wait_mode="any"` has returned one that answers.

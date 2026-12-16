---
name: opus-check
description: Run read-only pre-publish code spot checks via Claude Opus 5.5 over Antigravity ConversationService RPC (with agy CLI fallback) and native conversation://<id> links. Use before publishing code, mods, or skills, or when asked for an OpusCheck or final verdict.
---

# OpusCheck

Run a strictly read-only, pre-publish quality audit using `claude-opus-5-5-high` in a native Antigravity conversation (`conversation://<id>`), with automatic `agy --print` CLI fallback outside the Desktop App.

## Workflow

1. **Start the audit.** Launch an isolated Opus 5.5 conversation against target files and optional upstream reference docs:
   ```bash
   python scripts/opus_check.py start \
     --files <path1> [<path2>...] \
     --reference-files [<ref1>...] \
     --criteria "<extra checks>" \
     --effort high
   ```
   In `auto` mode (default), `start` uses `POST http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/CreateConversation` when `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are present, and falls back to `agy --print --output-format json --model claude-opus-5-5-<effort>` otherwise.
2. **Surface the native link and wait.** Immediately link `[Open Native OpusCheck Conversation](conversation://<id>)` from the JSON output. Set a `schedule` timer (30–60s) and poll with:
   ```bash
   python scripts/opus_check.py status --id <conversationId>
   ```
3. **Collect and verify.** Once `runState` reaches `RUN_STATE_IDLE`, extract the final `PLANNER_RESPONSE`, validate Line 1, and optionally save or archive:
   ```bash
   python scripts/opus_check.py collect --id <conversationId> --out <report.md> --archive
   ```
   Confirm `statusValid` is `true` and `verifiedModel` begins with `claude-opus-5-5-`.

## Mandatory Verdict Statuses (Line 1)

Line 1 of every audit response MUST be exactly one of:
- `Pass`
- `Pass with a few changes`
- `Minor overhaul`
- `Major overhaul`
- `Scrap the whole thing and start over`

## Four Audit Tenets

1. **Idiomaticity**: Language idioms, framework/platform conventions, and upstream validator rules.
2. **Maintainability**: Symbol/API stability, modular boundaries, teardown/unload safety, locking, and leak hygiene.
3. **Readability**: Control flow clarity, naming, comment signal-to-noise ratio, and minimal complexity.
4. **Overall Functionality as Claimed**: Code vs README/settings/description parity, edge cases, and stability hazards.

## References

- [Prompt Rubric](references/prompt-rubric.md) — 5-tier verdict criteria, 4-tenet checklist, and copy-paste prompt template.
- [Architecture & Modes](references/architecture-and-modes.md) — RPC vs `/swarm`, `invoke_subagent`, `agy --print`, and why a stdlib script beats a boot-time MCP.
- [README](README.md) — installation, CLI flags, and self-test usage.
- [License](LICENSE) — Creative Commons Attribution 4.0 International (`CC BY 4.0`).

## Anti-Patterns

- DO NOT treat a `RUN_STATE_RUNNING` transcript as complete; wait for `RUN_STATE_IDLE` before running `collect` (unless explicitly passing `--force`).
- DO NOT allow the OpusCheck conversation to edit, create, delete, compile, or install files; keep every audit strictly read-only.
- DO NOT omit `--reference-files` when upstream validator or style guides exist for the audited target.

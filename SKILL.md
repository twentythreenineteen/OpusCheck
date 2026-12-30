---
name: opus-check
description: Run read-only pre-publish code spot checks via a nested Claude Opus 5.5 subagent over LanguageServerService StartCascade (with agy CLI fallback) and native conversation://<id> links. Use before publishing code, mods, or skills, or when asked for an OpusCheck or final verdict.
---

# OpusCheck

Run a strictly read-only, pre-publish quality audit using `claude-opus-5-5-<effort>` (default `high`) in a nested Antigravity subagent (`conversation://<id>`, attached via `StartCascade`), with automatic `agy --print` CLI fallback outside the Desktop App.

All commands below assume your working directory is this skill folder (otherwise pass the full path to `scripts/opus_check.py`).

## Workflow

1. **Start the audit.** Spawn a nested Opus 5.5 subagent against target files and optional upstream reference docs:
   ```bash
   python scripts/opus_check.py start \
     --files <path1> [<path2>...] \
     --reference-files [<ref1>...] \
     --criteria "<extra checks>" \
     --effort high
   ```
   In `auto` mode (default), `start` resolves the live model enum via `GetCascadeModelConfigData`, spawns a nested subagent via `StartCascade` (with `parentConversationId` = `$ANTIGRAVITY_CONVERSATION_ID` and `subagentDescriptor`), delivers the audit as `"Message from Parent Agent"` via `SendAgentMessage`, and wakes the executor with an empty `SendUserCascadeMessage` (zero `USER_INPUT` steps). Pass `--detached` to omit `parentConversationId`, or `--parent-id <id>` / `--role <label>` to customize. Outside Desktop, it falls back to `agy --print --output-format json --model claude-opus-5-5-<effort>`.
2. **Surface the native link and wait.** Immediately link `[Open Nested OpusCheck Subagent](conversation://<id>)` from the JSON output. The child appears in `manage_subagents(Action="list")` as `type: "opus-check"`, replies natively via `send_message`, and accepts follow-up messages directly via built-in `send_message` (no script polling needed; `status` remains available for programmatic inspection):
   ```bash
   python scripts/opus_check.py status --id <conversationId>
   ```
3. **Collect and verify (optional for Markdown export/verification).** Once idle, extract the audit (from `send_message` or `PLANNER_RESPONSE`), validate Line 1, verify `responseModel` from `GetCascadeTrajectoryGeneratorMetadata`, and optionally save or archive:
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

- DO NOT treat a `CASCADE_RUN_STATUS_RUNNING` transcript as complete; wait for `CASCADE_RUN_STATUS_IDLE` (or the native subagent-idle wakeup) before running `collect` (unless explicitly passing `--force`).
- DO NOT allow the OpusCheck conversation to edit, create, delete, compile, or install files; keep every audit strictly read-only.
- DO NOT omit `--reference-files` when upstream validator or style guides exist for the audited target.

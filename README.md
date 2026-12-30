# OpusCheck

A portable Antigravity skill for running strictly read-only, pre-publish code spot checks via a nested **Claude Opus 5.5** (`claude-opus-5-5-high`) subagent attached to the current conversation via `LanguageServerService/StartCascade`, viewable directly inside Antigravity Desktop via native `conversation://<id>` links, with automatic `agy --print` CLI fallback.

## Install

Copy **this entire folder** as `opus-check` into your agent skills directory:

| Agent | Project scope | User scope |
|---|---|---|
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` |
| Claude Code | `.claude/skills/` | `~/.claude/skills/` |
| Codex | `.agents/skills/` | `~/.agents/skills/` |
| OpenCode | `.opencode/skills/` | `~/.config/opencode/skills/` |

Requires Python 3.8+ (standard library only, zero external packages).

## Quick Start

```bash
# 1. Start a read-only Opus 5.5 audit (auto-selects RPC in Antigravity, or agy CLI outside)
python scripts/opus_check.py start \
  --files path/to/file1.py path/to/file2.cpp \
  --reference-files path/to/spec.md \
  --effort high

# 2. Poll runState & transcript progress
python scripts/opus_check.py status --id <conversationId>

# 3. Collect, validate Line 1 verdict, write report, and optionally archive
python scripts/opus_check.py collect --id <conversationId> --out report.md --archive

# Run offline self-tests
python scripts/opus_check.py --self-test
```

## Five-Tier Verdict Scale

Every OpusCheck response begins on **Line 1** with exactly one of:

1. `Pass`
2. `Pass with a few changes`
3. `Minor overhaul`
4. `Major overhaul`
5. `Scrap the whole thing and start over`

Each file is audited across four tenets: **Idiomaticity**, **Maintainability**, **Readability**, and **Overall Functionality as Claimed**. See [Prompt Rubric](references/prompt-rubric.md) and [Architecture & Modes](references/architecture-and-modes.md).

## Native Antigravity Links

When started in `rpc` mode (the default inside Antigravity when `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are present), `start` attaches the child to `$ANTIGRAVITY_CONVERSATION_ID` with `subagentDescriptor`, delivers the prompt as `"Message from Parent Agent"` via `SendAgentMessage` (zero `USER_INPUT` steps), enables native `manage_subagents` and bidirectional `send_message`, and returns a clickable `conversation://<id>` URI:

```markdown
[Open Nested OpusCheck Subagent](conversation://<conversationId>)
```

## License

Licensed under the [Creative Commons Attribution 4.0 International Public License](LICENSE) (`CC BY 4.0`).

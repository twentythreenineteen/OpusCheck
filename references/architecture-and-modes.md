# OpusCheck Architecture and Execution Modes

## Transport Comparison

| Mechanism | Native `conversation://<id>` View | Explicit `claude-opus-5-5-high` Selection | Transcript Model Verification | Async Long-Review Safe | Best Fit |
|---|---|---|---|---|---|
| **`ConversationService/CreateConversation` RPC** (`scripts/opus_check.py` primary) | Yes (first-class Desktop conversation) | Yes (`"model": "claude-opus-5-5-high"`) | Yes (`transcript_full.jsonl`) | Yes (`RUN_STATE_IDLE` polling + `schedule`) | Pre-publish spot checks inside Antigravity |
| **`agy --print --output-format json`** (`scripts/opus_check.py` fallback) | Optional CLI session | Yes (`--model claude-opus-5-5-high`) | CLI JSON stdout | Yes (`--print-timeout 0`) | Headless CI, terminals, or outside Desktop App |
| **`invoke_subagent` / `run_workflow`** | Subagent-scoped | Inherits agent/profile defaults | Parent transcript | Bounded by turn | In-loop delegated implementation & review |
| **`/swarm`** | Worker lanes | Orchestrated multi-worker | Swarm artifacts | Turn/worker managed | Parallel multi-ticket feature builds |

## Why a Stdlib Skill Script Was Chosen Over a Boot-Time MCP Server

1. **Runtime CSRF Token Boundary**: Antigravity's local Language Server injects `ANTIGRAVITY_LS_ADDRESS` and a per-session `ANTIGRAVITY_CSRF_TOKEN` into agent shell (`run_command`) environments at runtime. Boot-time MCP servers (such as `openagy`) are spawned before/outside that token injection or lack the live session token, resulting in `HTTP 401` errors when calling `ConversationService`.
2. **240-Second MCP Timeout Ceiling**: Deep Opus 5.5 reviews that read multi-hundred-line files and upstream standards in ~180-line slices routinely exceed 240 seconds. Synchronous MCP tool calls time out before completion. `ConversationService/CreateConversation` returns immediately with a `conversationId`, letting the orchestrator pair `schedule` timers with `GetConversation` (`runState == "RUN_STATE_IDLE"`).
3. **Zero Third-Party Dependencies**: `scripts/opus_check.py` uses only Python 3.8+ standard library modules (`urllib.request`, `json`, `subprocess`, `argparse`, `pathlib`, `unittest`), making the skill portable across Windows, macOS, and Linux without `pip install` or virtual environments.

## Project Scoping & HTTP 400 Fallback

When `ANTIGRAVITY_PROJECT_ID` is set in the shell environment, `start` includes `"projectId"` in `CreateConversation` so the new conversation appears under the caller's project. If the Language Server rejects an unrecognized or mismatched `projectId` with `HTTP 400`, `opus_check.py` retries once without `projectId` so the audit still launches cleanly.

## Optional Future MCP Wrapper Path

If Antigravity exposes `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` dynamically to MCP tool invocations (or adds native asynchronous job polling to `openagy`), `opus_check.py` can remain the core library behind a thin MCP adapter (`start_opus_check` returning `conversationId`, `poll_opus_check`, `collect_opus_check`) without changing the rubric, verdict contract, or transcript verification logic.

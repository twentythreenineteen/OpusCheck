# OpusCheck Architecture and Execution Modes

## Transport Comparison

| Mechanism | Native `conversation://<id>` View | Explicit `claude-opus-5-5-high` Selection | Transcript Model Verification | Async Long-Review Safe | Best Fit |
|---|---|---|---|---|---|
| **`LanguageServerService/StartCascade` + `SendUserCascadeMessage`** (`scripts/opus_check.py` primary) | Yes (nested subagent attached to parent, `nestingDepth: 1`) | Yes (live `GetCascadeModelConfigData` lookup, e.g. `MODEL_PLACEHOLDER_M402` → `claude-opus-5-5-high`) | Yes (`GetCascadeTrajectoryGeneratorMetadata` + `transcript_full.jsonl`) | Yes (native idle wakeup + `CASCADE_RUN_STATUS_IDLE` polling) | Pre-publish spot checks inside Antigravity |
| **`agy --print --output-format json`** (`scripts/opus_check.py` fallback) | Optional CLI session | Yes (`--model claude-opus-5-5-high`) | CLI JSON stdout | Yes (`--print-timeout 0`) | Headless CI, terminals, or outside Desktop App |
| **`invoke_subagent` / `run_workflow`** | Subagent-scoped | Fixed Gemini/Orchestrator enum only (no Claude 5.5) | Parent transcript | Bounded by turn | In-loop delegated Gemini/Orchestrator subagents |
| **`/swarm`** | Worker lanes | Orchestrated multi-worker | Swarm artifacts | Turn/worker managed | Parallel multi-ticket feature builds |

## Why a Stdlib Skill Script Was Chosen Over a Boot-Time MCP Server

1. **Runtime CSRF Token Boundary**: Antigravity's local Language Server injects `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CONVERSATION_ID`, and a per-session `ANTIGRAVITY_CSRF_TOKEN` into agent shell (`run_command`) environments at runtime. Boot-time MCP servers (such as `openagy`) are spawned before/outside that token injection or lack the live session token, resulting in `HTTP 401` errors when calling local RPCs.
2. **240-Second MCP Timeout Ceiling**: Deep Opus 5.5 reviews that read multi-hundred-line files and upstream standards in ~180-line slices routinely exceed 240 seconds. Synchronous MCP tool calls time out before completion. `StartCascade` + `SendUserCascadeMessage` returns immediately with a nested `cascadeId`, triggers a native parent idle wakeup on completion, and also supports polling via `GetCascadeTrajectory` (`status == "CASCADE_RUN_STATUS_IDLE"`).
3. **Zero Third-Party Dependencies**: `scripts/opus_check.py` uses only Python 3.8+ standard library modules (`urllib.request`, `json`, `subprocess`, `argparse`, `pathlib`, `unittest`), making the skill portable across Windows, macOS, and Linux without `pip install` or virtual environments.

## Parent Nesting & Native Subagent Messaging

To match native `invoke_subagent` behavior (so `manage_subagents(Action="list")` shows role/type and built-in `send_message` works in both directions), `start` executes a 3-RPC bootstrap:

1. **`StartCascade`**:
   - `source`: `"CORTEX_TRAJECTORY_SOURCE_SUBAGENT"` (or `CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT` when `--detached`)
   - `trajectoryType`: `"CORTEX_TRAJECTORY_TYPE_CASCADE"`
   - `requestedModel`: live enum ID from `GetCascadeModelConfigData` (fallback `OPUS_MODEL_IDS`)
   - `parentConversationId`: defaults to `$ANTIGRAVITY_CONVERSATION_ID` (`--parent-id` overrides, `--detached` omits)
   - `subagentDescriptor`: `{"typeName": "opus-check", "role": "Opus Code Reviewer"}` (omitted when `--detached`; `sourceMetadata` is intentionally omitted on `StartCascade` to avoid cross-project 403 checks)
2. **`SendAgentMessage`**: delivers the prompt with `senderId: <parentId>`, `displayTitle: "Message from Parent Agent"`, and `sourceMetadata` from `$ANTIGRAVITY_SOURCE_METADATA` (creating a `SYSTEM_MESSAGE` / `eventType: "agent_message"` step instead of a `USER_INPUT` step).
3. **Empty `SendUserCascadeMessage` wakeup**: passes `items: []`, `messageOrigin: "AGENT_MESSAGE_ORIGIN_SUBAGENT"`, and `cascadeConfig.plannerConfig.planModel` so the executor initializes with the requested Claude Opus 5.5 tier and drains the queued parent message with zero `USER_INPUT` steps. Follow-up built-in `send_message` calls wake the subagent directly and preserve the model.

## Optional Future MCP Wrapper Path

If Antigravity exposes `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CONVERSATION_ID`, and `ANTIGRAVITY_CSRF_TOKEN` dynamically to MCP tool invocations (or adds native asynchronous job polling to `openagy`), `opus_check.py` can remain the core library behind a thin MCP adapter (`start_opus_check` returning `conversationId`, `poll_opus_check`, `collect_opus_check`) without changing the rubric, verdict contract, or transcript verification logic.

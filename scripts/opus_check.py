#!/usr/bin/env python3
"""OpusCheck: Read-only pre-publish code spot checks via Claude Opus 5.5."""

from __future__ import annotations

import argparse
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

ALLOWED_STATUSES: Tuple[str, ...] = (
    "Pass",
    "Pass with a few changes",
    "Minor overhaul",
    "Major overhaul",
    "Scrap the whole thing and start over",
)

EFFORT_LEVELS: Tuple[str, ...] = ("low", "medium", "high")

IDLE_STATES: Tuple[str, ...] = ("CASCADE_RUN_STATUS_IDLE", "RUN_STATE_IDLE")

OPUS_MODEL_IDS: Dict[str, str] = {
    "low": "MODEL_PLACEHOLDER_M400",
    "medium": "MODEL_PLACEHOLDER_M401",
    "high": "MODEL_PLACEHOLDER_M402",
}

DEFAULT_TRAJECTORY_SOURCE = "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT"
SUBAGENT_TRAJECTORY_SOURCE = "CORTEX_TRAJECTORY_SOURCE_SUBAGENT"
DEFAULT_TRAJECTORY_TYPE = "CORTEX_TRAJECTORY_TYPE_CASCADE"
DEFAULT_SUBAGENT_TYPE = "opus-check"
DEFAULT_SUBAGENT_ROLE = "Opus Code Reviewer"
PARENT_MESSAGE_TITLE = "Message from Parent Agent"


def build_prompt(
    files: List[str],
    reference_files: Optional[List[str]] = None,
    criteria: str = "",
) -> str:
    """Build the strictly read-only Opus 5.5 pre-publish spot-check prompt."""
    if not files:
        raise ValueError("At least one target file is required")
    refs = reference_files or []
    lines = [
        "You are performing a strict, read-only pre-publication spot-check audit using Claude Opus 5.5.",
        "",
        "CONSTRAINTS:",
        "1. STRICTLY READ-ONLY: Do NOT edit, create, delete, compile, or install any files.",
        "2. CONTEXT-MODE HOOK: `read_file` has an 8 KB (~200-line) cutoff per call. Always pass `StartLine` and `EndLine` in ~180-line slices (in parallel where possible) so you inspect EVERY SINGLE LINE of each file without triggering hook denials.",
        "3. OUTPUT PLACEMENT: Put the COMPLETE audit starting on Line 1 with the exact verdict string in your `send_message` reply to the parent agent (when spawned as a nested subagent) and/or your final assistant response (when standalone).",
        "",
    ]
    if refs:
        lines.append("STEP 1 - LOAD REFERENCE STANDARDS:")
        lines.append("Read these reference files first (using ~180-line slices when large):")
        for r in refs:
            lines.append(f"- `{r}`")
        lines.append("")
        step_files = "STEP 2"
        step_out = "STEP 3"
    else:
        step_files = "STEP 1"
        step_out = "STEP 2"

    lines.append(f"{step_files} - INSPECT TARGET FILES IN FULL:")
    lines.append("Read every line (via parallel ~180-line `StartLine`/`EndLine` slices) of:")
    for idx, f in enumerate(files, start=1):
        lines.append(f"{idx}. `{f}`")
    lines.append("")

    if criteria.strip():
        lines.append("ADDITIONAL AUDIT CRITERIA:")
        lines.append(criteria.strip())
        lines.append("")

    lines.extend([
        f"{step_out} - OUTPUT FORMAT (MANDATORY):",
        "Line 1 of your final response MUST BE ONLY one of these exact status strings (nothing before it, no markdown heading hashes on line 1):",
        "- Pass",
        "- Pass with a few changes",
        "- Minor overhaul",
        "- Major overhaul",
        "- Scrap the whole thing and start over",
        "",
        "Immediately beneath Line 1, include:",
        "- Individual verdicts per target file (when inspecting multiple files) using the same 5-tier scale.",
        "- For EACH file, a deep, line-referenced audit organized under these 4 headings:",
        "  1. Idiomaticity (language idioms, framework/platform conventions, and upstream validator rules)",
        "  2. Maintainability (symbol/API stability, modular boundaries, teardown/unload safety, locking, and leak hygiene)",
        "  3. Readability (control flow clarity, naming, comment signal-to-noise ratio, and minimal complexity)",
        "  4. Overall Functionality as Claimed (code vs README/settings/description parity, edge cases, and stability hazards)",
        "- A prioritized pre-publish checklist separating **Must-Fix Before Publishing** from **Recommended Polish**.",
        "",
        "Cite exact file paths, line numbers, and symbol/function names you directly read. Do not skip any section of any file.",
    ])
    return "\n".join(lines)


def validate_status_line(content: str) -> Tuple[str, bool]:
    """Return (first_non_empty_line, is_valid_status) from response content."""
    cleaned = content.lstrip("\ufeff")
    for raw in cleaned.splitlines():
        stripped = raw.strip()
        if stripped:
            return stripped, stripped in ALLOWED_STATUSES
    return "", False


def get_app_data_dir() -> pathlib.Path:
    """Resolve Antigravity AppData directory."""
    val = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if val:
        return pathlib.Path(val)
    return pathlib.Path.home() / ".gemini" / "antigravity"


def load_transcript(conv_id: str, app_data_dir: Optional[pathlib.Path] = None) -> List[Dict[str, Any]]:
    """Load transcript_full.jsonl (falling back to transcript.jsonl) for a conversation."""
    root = app_data_dir or get_app_data_dir()
    logs_dir = root / "brain" / conv_id / ".system_generated" / "logs"
    for filename in ("transcript_full.jsonl", "transcript.jsonl"):
        path = logs_dir / filename
        if path.exists():
            rows: List[Dict[str, Any]] = []
            for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if line:
                    rows.append(json.loads(line))
            return rows
    return []


def summarize_transcript(rows: List[Dict[str, Any]]) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """Return sorted models seen and metadata for the latest transcript step."""
    models = sorted({str(r["model"]) for r in rows if r.get("model")})
    if not rows:
        return models, None
    last = rows[-1]
    latest = {
        "step_index": last.get("step_index"),
        "type": last.get("type"),
        "status": last.get("status"),
        "has_content": bool(last.get("content")),
    }
    return models, latest


def extract_latest_send_message(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return synthetic message row from the latest send_message tool call with non-empty Message."""
    for row in reversed(rows):
        for tc in reversed(row.get("tool_calls") or []):
            if tc.get("name") == "send_message":
                msg = str((tc.get("args") or {}).get("Message") or "").strip()
                if msg:
                    return {"content": msg, "model": row.get("model"), "step_index": row.get("step_index")}
    return None


def extract_latest_planner_response(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the most recent PLANNER_RESPONSE entry that has non-empty content."""
    for row in reversed(rows):
        if row.get("type") == "PLANNER_RESPONSE" and row.get("content"):
            return row
    return None


def ls_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Call Antigravity's local Connect HTTP+JSON LanguageServerService."""
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        raise RuntimeError("Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN in environment")
    url = f"http://{addr}/exa.language_server_pb.LanguageServerService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} on {method}: {body}") from exc


def resolve_opus_model_id(
    effort: str,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
) -> str:
    """Resolve the live LanguageServer enum ID for Claude Opus 5.5 at the given effort."""
    target_label = f"Claude Opus 5.5 ({effort.capitalize()})"
    try:
        data = rpc_fn("GetCascadeModelConfigData", {})
    except RuntimeError:
        return OPUS_MODEL_IDS[effort]
    for cfg in data.get("clientModelConfigs", []):
        if cfg.get("label") == target_label:
            model_id = (cfg.get("modelOrAlias") or {}).get("model")
            if model_id:
                return str(model_id)
    raise RuntimeError(f"Model {target_label!r} not returned by GetCascadeModelConfigData")


def extract_response_models(gen_meta: Dict[str, Any]) -> List[str]:
    """Return sorted responseModel names recorded by GetCascadeTrajectoryGeneratorMetadata."""
    models = set()
    for entry in gen_meta.get("generatorMetadata", []):
        if isinstance(entry, dict):
            cm = entry.get("chatModel") or {}
            rm = cm.get("responseModel") or cm.get("modelName")
            if rm:
                models.add(str(rm))
    return sorted(models)


def parse_tool_source_metadata() -> Optional[Dict[str, Any]]:
    """Extract clean ToolSourceMetadata from ANTIGRAVITY_SOURCE_METADATA if present."""
    raw = os.environ.get("ANTIGRAVITY_SOURCE_METADATA", "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("tool"), dict):
        return {"tool": parsed["tool"]}
    return None


def create_subagent_rpc(
    prompt_text: str,
    effort: str,
    tags: List[str],
    parent_id: Optional[str] = None,
    detached: bool = False,
    role: str = DEFAULT_SUBAGENT_ROLE,
    type_name: str = DEFAULT_SUBAGENT_TYPE,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
) -> Dict[str, Any]:
    """Spawn a nested Opus 5.5 subagent via StartCascade + SendAgentMessage + empty wakeup."""
    model_id = resolve_opus_model_id(effort, rpc_fn=rpc_fn)
    model_slug = f"claude-opus-5-5-{effort}"

    resolved_parent: Optional[str] = None
    if not detached:
        pid = (parent_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")).strip()
        if pid:
            resolved_parent = pid

    start_payload: Dict[str, Any] = {
        "source": SUBAGENT_TRAJECTORY_SOURCE if resolved_parent else DEFAULT_TRAJECTORY_SOURCE,
        "trajectoryType": DEFAULT_TRAJECTORY_TYPE,
        "requestedModel": model_id,
    }
    if tags:
        start_payload["tags"] = tags
    if resolved_parent:
        start_payload["parentConversationId"] = resolved_parent
        start_payload["subagentDescriptor"] = {"typeName": type_name, "role": role}

    res = rpc_fn("StartCascade", start_payload)
    conv_id = res.get("cascadeId") or (res.get("conversation") or {}).get("id")
    if not conv_id:
        raise RuntimeError(f"StartCascade did not return cascadeId: {res}")

    if resolved_parent:
        msg_payload: Dict[str, Any] = {
            "recipient": conv_id,
            "senderId": resolved_parent,
            "content": prompt_text,
            "displayTitle": PARENT_MESSAGE_TITLE,
        }
        src_meta = parse_tool_source_metadata()
        if src_meta:
            msg_payload["sourceMetadata"] = src_meta
        rpc_fn("SendAgentMessage", msg_payload)
        # Initialize executor CascadeConfig and drain queued parent message with zero USER_INPUT steps
        rpc_fn(
            "SendUserCascadeMessage",
            {
                "cascadeId": conv_id,
                "items": [],
                "messageOrigin": "AGENT_MESSAGE_ORIGIN_SUBAGENT",
                "cascadeConfig": {"plannerConfig": {"planModel": model_id}},
            },
        )
    else:
        rpc_fn(
            "SendUserCascadeMessage",
            {
                "cascadeId": conv_id,
                "items": [{"text": prompt_text}],
                "cascadeConfig": {"plannerConfig": {"planModel": model_id}},
            },
        )

    nesting_depth: Optional[int] = None
    try:
        meta = rpc_fn("GetConversationMetadata", {"conversationId": conv_id}).get("metadata", {})
        nesting_depth = meta.get("nestingDepth")
        if meta.get("parentConversationId"):
            resolved_parent = meta["parentConversationId"]
    except RuntimeError:
        pass

    return {
        "ok": True,
        "mode": "rpc",
        "conversationId": conv_id,
        "conversationLink": f"conversation://{conv_id}",
        "parentConversationId": resolved_parent,
        "nestingDepth": nesting_depth,
        "typeName": type_name if resolved_parent else None,
        "role": role if resolved_parent else None,
        "model": model_slug,
        "requestedModel": model_id,
    }


def find_agy_binary() -> Optional[str]:
    """Locate the agy CLI executable across Windows and POSIX PATH."""
    for name in ("agy", "agy.EXE", "agy.exe", "agy.cmd"):
        found = shutil.which(name)
        if found:
            return found
    return None


def run_cli_mode(prompt_text: str, model: str) -> Dict[str, Any]:
    """Fallback execution via `agy --print --output-format json`."""
    agy_bin = find_agy_binary()
    if not agy_bin:
        raise RuntimeError("agy CLI binary not found in PATH")
    proc = subprocess.run(
        [agy_bin, "--print", "--output-format", "json", "--model", model],
        input=prompt_text,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"agy CLI exited with {proc.returncode}: {err}")

    raw_out = proc.stdout.strip()
    content = raw_out
    conv_id: Optional[str] = None
    try:
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict):
            conv_id = parsed.get("conversationId") or parsed.get("conversation_id")
            content = str(
                parsed.get("result")
                or parsed.get("content")
                or parsed.get("text")
                or raw_out
            )
    except json.JSONDecodeError:
        pass

    status_line, status_valid = validate_status_line(content)
    return {
        "ok": status_valid,
        "mode": "cli",
        "conversationId": conv_id,
        "conversationLink": f"conversation://{conv_id}" if conv_id else None,
        "model": model,
        "statusLine1": status_line,
        "statusValid": status_valid,
        "content": content,
    }


def cmd_start(args: argparse.Namespace) -> int:
    prompt_text = build_prompt(args.files, args.reference_files, args.criteria)
    model = f"claude-opus-5-5-{args.effort}"
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    title = args.title.strip() or f"OpusCheck: {', '.join(pathlib.Path(f).name for f in args.files[:2])}"

    rpc_ready = bool(
        os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        and os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    )
    if args.mode == "rpc" and not rpc_ready:
        raise RuntimeError("ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN are required for rpc mode")

    use_rpc = args.mode == "rpc" or (args.mode == "auto" and rpc_ready)
    if use_rpc:
        out = create_subagent_rpc(
            prompt_text,
            args.effort,
            tags,
            parent_id=args.parent_id,
            detached=args.detached,
            role=args.role,
        )
        print(json.dumps(out, indent=2))
        return 0

    out = run_cli_mode(prompt_text, model)
    print(json.dumps(out, indent=2))
    return 0 if out.get("statusValid") else 2


def extract_latest_step_response(traj: Dict[str, Any]) -> Optional[str]:
    """Fallback extractor for the latest PLANNER_RESPONSE text from GetCascadeTrajectory."""
    for step in reversed(traj.get("steps", [])):
        pr = step.get("plannerResponse") or {}
        text = pr.get("modifiedResponse") or pr.get("response") or ""
        if text:
            return str(text)
    return None


def get_status(
    conv_id: str,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
    app_data_dir: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    """Query GetCascadeTrajectory, generator metadata, and local transcript progress."""
    res = rpc_fn("GetCascadeTrajectory", {"cascadeId": conv_id})
    traj = res.get("trajectory", {}) if isinstance(res, dict) else {}
    meta = traj.get("metadata", {}) if isinstance(traj, dict) else {}
    run_state = res.get("status") if isinstance(res, dict) else None

    rows = load_transcript(conv_id, app_data_dir=app_data_dir)
    transcript_models, latest = summarize_transcript(rows)
    server_models: List[str] = []
    try:
        server_models = extract_response_models(
            rpc_fn("GetCascadeTrajectoryGeneratorMetadata", {"cascadeId": conv_id})
        )
    except RuntimeError:
        pass
    models = sorted(set(transcript_models) | set(server_models))
    return {
        "conversationId": conv_id,
        "runState": run_state,
        "parentConversationId": meta.get("parentConversationId"),
        "nestingDepth": meta.get("nestingDepth"),
        "stepCount": len(rows) or res.get("numTotalSteps", 0),
        "latestStep": latest,
        "modelsSeen": models,
    }


def cmd_status(args: argparse.Namespace) -> int:
    print(json.dumps(get_status(args.id), indent=2))
    return 0


def archive_conversation(
    conv_id: str,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
) -> Dict[str, Any]:
    """Archive a cascade via LanguageServerService/UpdateConversationAnnotations."""
    rpc_fn(
        "UpdateConversationAnnotations",
        {
            "cascadeId": conv_id,
            "annotations": {"archived": True},
            "mergeAnnotations": True,
        },
    )
    return {"ok": True, "conversationId": conv_id, "archived": True}


def collect_result(
    conv_id: str,
    out_path: Optional[str] = None,
    archive: bool = False,
    force: bool = False,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
    app_data_dir: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    """Collect the final PLANNER_RESPONSE, validate Line 1, verify model, and optionally save/archive."""
    res = rpc_fn("GetCascadeTrajectory", {"cascadeId": conv_id})
    traj = res.get("trajectory", {}) if isinstance(res, dict) else {}
    run_state = res.get("status") if isinstance(res, dict) else None
    if run_state not in IDLE_STATES and not force:
        raise RuntimeError(f"Subagent {conv_id} is not idle (runState={run_state}); pass --force to collect anyway")

    rows = load_transcript(conv_id, app_data_dir=app_data_dir)
    final_msg = extract_latest_planner_response(rows)
    content = str(final_msg["content"]).lstrip("\ufeff") if final_msg else (extract_latest_step_response(traj) or "").lstrip("\ufeff")
    status_line, status_valid = validate_status_line(content)
    if not status_valid:
        sent_msg = extract_latest_send_message(rows)
        if sent_msg:
            sent_content = str(sent_msg["content"]).lstrip("\ufeff")
            sent_line, sent_valid = validate_status_line(sent_content)
            if sent_valid or not content:
                final_msg = sent_msg
                content = sent_content
                status_line, status_valid = sent_line, sent_valid
    if not content:
        raise RuntimeError(f"No PLANNER_RESPONSE content found for {conv_id} (steps={len(rows)})")

    server_models: List[str] = []
    try:
        server_models = extract_response_models(
            rpc_fn("GetCascadeTrajectoryGeneratorMetadata", {"cascadeId": conv_id})
        )
    except RuntimeError:
        pass
    verified_model = server_models[-1] if server_models else (final_msg.get("model") if final_msg else None)

    if out_path:
        dest = pathlib.Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# OpusCheck Spot-Check Report\n\n"
            f"> **Nested Subagent**: [Open OpusCheck Subagent](conversation://{conv_id})  \n"
            f"> **Verified Model**: `{verified_model}`  \n"
            f"> **Run State**: `{run_state}` | **Verdict Line 1**: `{status_line}`\n\n"
            f"---\n\n"
        )
        dest.write_text(header + content + "\n", encoding="utf-8")

    if archive:
        archive_conversation(conv_id, rpc_fn=rpc_fn)

    return {
        "ok": status_valid,
        "conversationId": conv_id,
        "conversationLink": f"conversation://{conv_id}",
        "verifiedModel": verified_model,
        "statusLine1": status_line,
        "statusValid": status_valid,
        "content": content,
    }


def cmd_collect(args: argparse.Namespace) -> int:
    out = collect_result(args.id, out_path=args.out, archive=args.archive, force=args.force)
    print(json.dumps(out, indent=2))
    return 0 if out["statusValid"] else 2


def cmd_archive(args: argparse.Namespace) -> int:
    print(json.dumps(archive_conversation(args.id), indent=2))
    return 0


class OpusCheckSelfTests(unittest.TestCase):
    """Offline deterministic self-tests for OpusCheck."""

    def test_prompt_building(self) -> None:
        prompt = build_prompt(
            files=["a.py", "b.py"],
            reference_files=["ref.md"],
            criteria="Verify thread safety.",
        )
        self.assertIn("STRICTLY READ-ONLY", prompt)
        self.assertIn("180-line", prompt)
        self.assertIn("StartLine", prompt)
        self.assertIn("EndLine", prompt)
        self.assertIn("`a.py`", prompt)
        self.assertIn("`ref.md`", prompt)
        self.assertIn("Verify thread safety.", prompt)
        for status in ALLOWED_STATUSES:
            self.assertIn(status, prompt)
        for tenet in (
            "Idiomaticity",
            "Maintainability",
            "Readability",
            "Overall Functionality as Claimed",
        ):
            self.assertIn(tenet, prompt)

    def test_status_validation(self) -> None:
        for status in ALLOWED_STATUSES:
            line, valid = validate_status_line(f"\ufeff\n  {status}  \nDetails here")
            self.assertEqual(line, status)
            self.assertTrue(valid)
        for bad in ("", "# Pass", "Pass.", "Verdict: Pass", "Ship it"):
            _, valid = validate_status_line(bad)
            self.assertFalse(valid, f"Expected rejection for {bad!r}")

    def test_transcript_parsing_and_collect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            conv_id = "test-conv-123"
            logs = root / "brain" / conv_id / ".system_generated" / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            rows = [
                {"step_index": 0, "type": "USER_INPUT", "model": "claude-opus-5-5-high", "content": "audit"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "model": "claude-opus-5-5-high", "content": ""},
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "model": "claude-opus-5-5-high",
                    "status": "DONE",
                    "content": "Pass with a few changes\n\nDetails...",
                },
            ]
            (logs / "transcript_full.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )

            archived_calls: List[Dict[str, Any]] = []

            def fake_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
                if method == "GetCascadeTrajectory":
                    return {
                        "status": "CASCADE_RUN_STATUS_IDLE",
                        "numTotalSteps": 3,
                        "trajectory": {"metadata": {"parentConversationId": "parent-1", "nestingDepth": 1}},
                    }
                if method == "GetCascadeTrajectoryGeneratorMetadata":
                    return {"generatorMetadata": [{"chatModel": {"responseModel": "claude-opus-5-5-high"}}]}
                if method == "UpdateConversationAnnotations":
                    archived_calls.append(payload)
                    return {}
                raise AssertionError(f"Unexpected RPC {method}")

            st = get_status(conv_id, rpc_fn=fake_rpc, app_data_dir=root)
            self.assertEqual(st["runState"], "CASCADE_RUN_STATUS_IDLE")
            self.assertEqual(st["parentConversationId"], "parent-1")
            self.assertEqual(st["nestingDepth"], 1)
            self.assertEqual(st["stepCount"], 3)
            self.assertEqual(st["modelsSeen"], ["claude-opus-5-5-high"])
            self.assertTrue(st["latestStep"]["has_content"])

            out_md = root / "out" / "report.md"
            collected = collect_result(
                conv_id, out_path=str(out_md), archive=True, rpc_fn=fake_rpc, app_data_dir=root
            )
            self.assertTrue(collected["ok"])
            self.assertTrue(collected["statusValid"])
            self.assertEqual(collected["statusLine1"], "Pass with a few changes")
            self.assertEqual(collected["verifiedModel"], "claude-opus-5-5-high")
            self.assertTrue(out_md.exists())
            self.assertIn("conversation://test-conv-123", out_md.read_text(encoding="utf-8"))
            self.assertEqual(len(archived_calls), 1)
            self.assertTrue(archived_calls[0]["annotations"]["archived"])
            self.assertTrue(archived_calls[0]["mergeAnnotations"])

            # Fallback to send_message payload when nested subagent wraps up with a summary line
            send_rows = [
                {
                    "step_index": 0,
                    "type": "PLANNER_RESPONSE",
                    "model": "claude-opus-5-5-low",
                    "tool_calls": [{"name": "send_message", "args": {"Message": "Pass\n\nAll good."}}],
                },
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "model": "claude-opus-5-5-low",
                    "content": "Sent audit to parent.",
                },
            ]
            (logs / "transcript_full.jsonl").write_text(
                "\n".join(json.dumps(r) for r in send_rows) + "\n", encoding="utf-8"
            )
            col_sent = collect_result(conv_id, rpc_fn=fake_rpc, app_data_dir=root)
            self.assertTrue(col_sent["statusValid"])
            self.assertEqual(col_sent["statusLine1"], "Pass")

            # Fallback to transcript.jsonl when transcript_full.jsonl is absent
            (logs / "transcript_full.jsonl").unlink()
            (logs / "transcript.jsonl").write_text(json.dumps(rows[2]) + "\n", encoding="utf-8")
            self.assertEqual(len(load_transcript(conv_id, app_data_dir=root)), 1)

    def test_create_subagent_start_cascade_payloads(self) -> None:
        calls: List[Tuple[str, Dict[str, Any]]] = []

        def fake_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
            calls.append((method, dict(payload)))
            if method == "GetCascadeModelConfigData":
                return {
                    "clientModelConfigs": [
                        {"label": "Claude Opus 5.5 (High)", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M402"}}
                    ]
                }
            if method == "StartCascade":
                return {"cascadeId": "child-ok"}
            if method in ("SendAgentMessage", "SendUserCascadeMessage"):
                return {}
            if method == "GetConversationMetadata":
                return {"metadata": {"parentConversationId": "parent-abc", "nestingDepth": 1}}
            raise AssertionError(f"Unexpected RPC {method}")

        res = create_subagent_rpc("audit prompt", "high", ["opus-check"], parent_id="parent-abc", rpc_fn=fake_rpc)
        methods = [m for m, _ in calls]
        self.assertEqual(
            methods,
            [
                "GetCascadeModelConfigData",
                "StartCascade",
                "SendAgentMessage",
                "SendUserCascadeMessage",
                "GetConversationMetadata",
            ],
        )
        start_body = calls[1][1]
        self.assertEqual(start_body["parentConversationId"], "parent-abc")
        self.assertEqual(start_body["source"], SUBAGENT_TRAJECTORY_SOURCE)
        self.assertEqual(start_body["trajectoryType"], DEFAULT_TRAJECTORY_TYPE)
        self.assertEqual(start_body["requestedModel"], "MODEL_PLACEHOLDER_M402")
        self.assertEqual(start_body["subagentDescriptor"], {"typeName": DEFAULT_SUBAGENT_TYPE, "role": DEFAULT_SUBAGENT_ROLE})
        self.assertEqual(start_body["tags"], ["opus-check"])
        msg_body = calls[2][1]
        self.assertEqual(msg_body["recipient"], "child-ok")
        self.assertEqual(msg_body["senderId"], "parent-abc")
        self.assertEqual(msg_body["content"], "audit prompt")
        self.assertEqual(msg_body["displayTitle"], PARENT_MESSAGE_TITLE)
        wake_body = calls[3][1]
        self.assertEqual(wake_body["cascadeId"], "child-ok")
        self.assertEqual(wake_body["items"], [])
        self.assertEqual(wake_body["messageOrigin"], "AGENT_MESSAGE_ORIGIN_SUBAGENT")
        self.assertEqual(wake_body["cascadeConfig"]["plannerConfig"]["planModel"], "MODEL_PLACEHOLDER_M402")
        self.assertEqual(res["conversationLink"], "conversation://child-ok")
        self.assertEqual(res["parentConversationId"], "parent-abc")
        self.assertEqual(res["nestingDepth"], 1)
        self.assertEqual(res["typeName"], DEFAULT_SUBAGENT_TYPE)
        self.assertEqual(res["role"], DEFAULT_SUBAGENT_ROLE)
        self.assertEqual(res["model"], "claude-opus-5-5-high")

    def test_detached_uses_user_cascade_message(self) -> None:
        calls: List[Tuple[str, Dict[str, Any]]] = []

        def fake_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
            calls.append((method, dict(payload)))
            if method == "GetCascadeModelConfigData":
                return {
                    "clientModelConfigs": [
                        {"label": "Claude Opus 5.5 (Low)", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M400"}}
                    ]
                }
            if method == "StartCascade":
                return {"cascadeId": "detached-ok"}
            if method == "SendUserCascadeMessage":
                return {}
            if method == "GetConversationMetadata":
                return {"metadata": {}}
            raise AssertionError(f"Unexpected RPC {method}")

        res = create_subagent_rpc("prompt", "low", ["opus-check"], detached=True, rpc_fn=fake_rpc)
        self.assertEqual([m for m, _ in calls], ["GetCascadeModelConfigData", "StartCascade", "SendUserCascadeMessage", "GetConversationMetadata"])
        self.assertEqual(calls[1][1]["source"], DEFAULT_TRAJECTORY_SOURCE)
        self.assertNotIn("parentConversationId", calls[1][1])
        self.assertNotIn("subagentDescriptor", calls[1][1])
        self.assertEqual(calls[2][1]["items"], [{"text": "prompt"}])
        self.assertIsNone(res["parentConversationId"])


def run_self_tests() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(OpusCheckSelfTests)
    buf = io.StringIO()
    result = unittest.TextTestRunner(stream=buf, verbosity=2).run(suite)
    print(buf.getvalue())
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OpusCheck: Claude Opus 5.5 pre-publish spot check")
    parser.add_argument("--self-test", action="store_true", help="Run deterministic offline unit tests")
    sub = parser.add_subparsers(dest="command")

    p_start = sub.add_parser("start", help="Launch a new Opus 5.5 spot-check audit")
    p_start.add_argument("--files", nargs="+", required=True, help="Target files to audit")
    p_start.add_argument("--reference-files", nargs="*", default=[], help="Reference/standard files")
    p_start.add_argument("--criteria", default="", help="Additional audit criteria")
    p_start.add_argument("--title", default="", help="Conversation title")
    p_start.add_argument("--effort", choices=EFFORT_LEVELS, default="high", help="Opus 5.5 effort tier")
    p_start.add_argument("--mode", choices=("auto", "rpc", "cli"), default="auto", help="Execution transport")
    p_start.add_argument("--tags", default="opus-check", help="Comma-separated conversation tags")
    p_start.add_argument("--parent-id", default=None, help="Parent conversation ID (defaults to ANTIGRAVITY_CONVERSATION_ID)")
    p_start.add_argument("--role", default=DEFAULT_SUBAGENT_ROLE, help="Subagent role label shown in manage_subagents and replies")
    p_start.add_argument("--detached", action="store_true", help="Omit parentConversationId to spawn unattached")

    p_status = sub.add_parser("status", help="Inspect conversation runState and transcript progress")
    p_status.add_argument("--id", required=True, help="Conversation ID")

    p_collect = sub.add_parser("collect", help="Extract and validate the final audit response")
    p_collect.add_argument("--id", required=True, help="Conversation ID")
    p_collect.add_argument("--out", default=None, help="Optional output Markdown file path")
    p_collect.add_argument("--archive", action="store_true", help="Archive conversation after collecting")
    p_collect.add_argument("--force", action="store_true", help="Collect even if runState is not IDLE")

    p_archive = sub.add_parser("archive", help="Archive an OpusCheck conversation")
    p_archive.add_argument("--id", required=True, help="Conversation ID")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_tests()
    if args.command == "start":
        return cmd_start(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "collect":
        return cmd_collect(args)
    if args.command == "archive":
        return cmd_archive(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())

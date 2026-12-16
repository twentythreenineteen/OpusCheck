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


def extract_latest_planner_response(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the most recent PLANNER_RESPONSE entry that has non-empty content."""
    for row in reversed(rows):
        if row.get("type") == "PLANNER_RESPONSE" and row.get("content"):
            return row
    return None


def ls_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Call Antigravity's local Connect HTTP+JSON ConversationService."""
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        raise RuntimeError("Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN in environment")
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} on {method}: {body}") from exc


def create_conversation_rpc(
    prompt_text: str,
    model: str,
    title: str,
    tags: List[str],
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
) -> Dict[str, Any]:
    """Create an Antigravity conversation, retrying once without projectId on HTTP 400."""
    payload: Dict[str, Any] = {
        "title": title,
        "model": model,
        "tags": tags,
        "prompt": [{"text": prompt_text}],
    }
    proj = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if proj:
        payload["projectId"] = proj

    try:
        res = rpc_fn("CreateConversation", payload)
    except RuntimeError as exc:
        if "projectId" in payload and "HTTP 400" in str(exc):
            payload.pop("projectId", None)
            res = rpc_fn("CreateConversation", payload)
        else:
            raise

    conv = res.get("conversation", res)
    conv_id = conv["id"]
    return {
        "ok": True,
        "mode": "rpc",
        "conversationId": conv_id,
        "conversationLink": f"conversation://{conv_id}",
        "model": model,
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
        out = create_conversation_rpc(prompt_text, model, title, tags)
        print(json.dumps(out, indent=2))
        return 0

    out = run_cli_mode(prompt_text, model)
    print(json.dumps(out, indent=2))
    return 0 if out.get("statusValid") else 2


def get_status(
    conv_id: str,
    rpc_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]] = ls_rpc,
    app_data_dir: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    """Query GetConversation and inspect local transcript progress."""
    res = rpc_fn("GetConversation", {"conversationId": conv_id})
    conv = res.get("conversation", res)
    state = conv.get("state", {})
    rows = load_transcript(conv_id, app_data_dir=app_data_dir)
    models, latest = summarize_transcript(rows)
    return {
        "conversationId": conv_id,
        "runState": state.get("runState"),
        "updateTime": state.get("updateTime"),
        "stepCount": len(rows),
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
    """Archive an Antigravity conversation via UpdateConversation."""
    rpc_fn(
        "UpdateConversation",
        {"conversationId": conv_id, "annotations": {"archived": True}},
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
    """Collect the final PLANNER_RESPONSE, validate Line 1, and optionally save/archive."""
    res = rpc_fn("GetConversation", {"conversationId": conv_id})
    conv = res.get("conversation", res)
    run_state = conv.get("state", {}).get("runState")
    if run_state != "RUN_STATE_IDLE" and not force:
        raise RuntimeError(f"Conversation {conv_id} is not idle (runState={run_state}); pass --force to collect anyway")

    rows = load_transcript(conv_id, app_data_dir=app_data_dir)
    final_msg = extract_latest_planner_response(rows)
    if not final_msg:
        raise RuntimeError(f"No PLANNER_RESPONSE content found for {conv_id} (steps={len(rows)})")

    content = str(final_msg["content"]).lstrip("\ufeff")
    status_line, status_valid = validate_status_line(content)
    verified_model = final_msg.get("model")

    if out_path:
        dest = pathlib.Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        header = (
            f"# OpusCheck Spot-Check Report\n\n"
            f"> **Native Conversation**: [Open OpusCheck Conversation](conversation://{conv_id})  \n"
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
                if method == "GetConversation":
                    return {"id": conv_id, "state": {"runState": "RUN_STATE_IDLE", "updateTime": "2026-12-16T00:00:00Z"}}
                if method == "UpdateConversation":
                    archived_calls.append(payload)
                    return {"id": conv_id, "annotations": payload["annotations"]}
                raise AssertionError(f"Unexpected RPC {method}")

            st = get_status(conv_id, rpc_fn=fake_rpc, app_data_dir=root)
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

            # Fallback to transcript.jsonl when transcript_full.jsonl is absent
            (logs / "transcript_full.jsonl").unlink()
            (logs / "transcript.jsonl").write_text(json.dumps(rows[2]) + "\n", encoding="utf-8")
            self.assertEqual(len(load_transcript(conv_id, app_data_dir=root)), 1)

    def test_create_conversation_project_id_retry(self) -> None:
        calls: List[Dict[str, Any]] = []
        old_proj = os.environ.get("ANTIGRAVITY_PROJECT_ID")
        os.environ["ANTIGRAVITY_PROJECT_ID"] = "proj-bad"
        try:
            def fake_rpc(method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
                calls.append(dict(payload))
                if len(calls) == 1:
                    raise RuntimeError("HTTP 400 on CreateConversation: invalid projectId")
                return {"conversation": {"id": "conv-ok"}}

            res = create_conversation_rpc("prompt", "claude-opus-5-5-high", "Title", ["opus-check"], rpc_fn=fake_rpc)
            self.assertEqual(len(calls), 2)
            self.assertIn("projectId", calls[0])
            self.assertNotIn("projectId", calls[1])
            self.assertEqual(res["conversationLink"], "conversation://conv-ok")
        finally:
            if old_proj is None:
                os.environ.pop("ANTIGRAVITY_PROJECT_ID", None)
            else:
                os.environ["ANTIGRAVITY_PROJECT_ID"] = old_proj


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

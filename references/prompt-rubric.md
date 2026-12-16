# OpusCheck Prompt Rubric

## Five-Tier Verdict Scale (Exact Line 1)

Line 1 of the OpusCheck response must contain **only** one of the following five exact strings (no leading `#`, quotes, or punctuation):

| Verdict | Meaning & Publication Gate |
|---|---|
| `Pass` | Ready to publish as-is. Zero correctness, safety, spec-parity, or upstream validator blockers; at most trivial optional suggestions. |
| `Pass with a few changes` | Sound architecture and core behavior, but 1–3 localized, low-risk fixes are needed before publishing (e.g., an unhandled edge case, missing validator annotation, or minor doc/setting mismatch). |
| `Minor overhaul` | Core approach works, but multiple files/sections need targeted cleanup (e.g., teardown/unload leaks, weak modularity, repeated fragile hooks, or noticeable doc-vs-code drift). |
| `Major overhaul` | Significant structural, concurrency, safety, or correctness flaws make the artifact unsafe or unmaintainable without substantial rework. |
| `Scrap the whole thing and start over` | Fundamentally broken design, wrong abstraction/target mechanism, or severe unrecoverable hazards; rewriting is cheaper and safer than patching. |

## Four Core Audit Tenets

Every inspected file is evaluated line-by-line under these four headings:

1. **Idiomaticity**
   - Adherence to target language idioms (e.g., C++23, Python 3 stdlib, TypeScript).
   - Compliance with platform/framework conventions (Win32/WinRT/XAML, SQLite, Windhawk 2.0 APIs, skill frontmatter/rules).
   - Conformance with upstream linters/validators (e.g., `#! ` prefixed 2.0 annotations, `// <module>.dll` comment placement above `SYMBOL_HOOK`, `[[clang::no_destroy]]` rules, global callback linkage).
2. **Maintainability**
   - Fragility of private symbols, offsets, or external contracts across OS/runtime updates.
   - Hook/API surface area, modular separation, and clear ownership boundaries.
   - Lifecycle hygiene: unload/shutdown teardown, thread affinity, lock ordering, and handle/memory leak prevention.
3. **Readability**
   - Control flow clarity, shallow nesting, and sensible helper extraction.
   - Descriptive naming for symbols, state machines, and configuration keys.
   - Comment quality (concise "why" comments rather than noisy narration or stale boilerplate).
4. **Overall Functionality as Claimed**
   - Exact parity between implementation and `@description`, `README`, settings schemas, or CLI help.
   - Subtle runtime edge cases (multi-monitor/mixed-DPI, auto-hide, regex/SQL escaping, Unicode/BOM, empty/error inputs).
   - Stability, security, and failure-recovery hazards under real workloads.

## Copy-Paste Audit Prompt Template

```text
You are performing a strict, read-only pre-publication spot-check audit using Claude Opus 5.5.

CONSTRAINTS:
1. STRICTLY READ-ONLY: Do NOT edit, create, delete, compile, or install any files.
2. CONTEXT-MODE HOOK: `read_file` has an 8 KB (~200-line) cutoff per call. Always pass `StartLine` and `EndLine` in ~180-line slices (in parallel where possible) so you inspect EVERY SINGLE LINE of each file without triggering hook denials.

STEP 1 - LOAD REFERENCE STANDARDS:
Read these reference files first (using ~180-line slices when large):
- `<path/to/reference.md>`

STEP 2 - INSPECT TARGET FILES IN FULL:
Read every line (via parallel ~180-line `StartLine`/`EndLine` slices) of:
1. `<path/to/target1>`
2. `<path/to/target2>`

STEP 3 - OUTPUT FORMAT (MANDATORY):
Line 1 of your final response MUST BE ONLY one of these exact status strings (nothing before it, no markdown heading hashes on line 1):
- Pass
- Pass with a few changes
- Minor overhaul
- Major overhaul
- Scrap the whole thing and start over

Immediately beneath Line 1, include:
- Individual verdicts per target file (when inspecting multiple files) using the same 5-tier scale.
- For EACH file, a deep, line-referenced audit organized under these 4 headings:
  1. Idiomaticity
  2. Maintainability
  3. Readability
  4. Overall Functionality as Claimed
- A prioritized pre-publish checklist separating **Must-Fix Before Publishing** from **Recommended Polish**.

Cite exact file paths, line numbers, and symbol/function names you directly read. Do not skip any section of any file.
```

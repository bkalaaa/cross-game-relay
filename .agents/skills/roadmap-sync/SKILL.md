---
name: roadmap-sync
description: End-of-task reconciliation check ensuring code changes stay aligned with ROADMAP.md, docs/SYSTEM_DESIGN.md, and docs/SYSTEM_DESIGN_AGENTS.md—either fixing accidental drift or updating the roadmap/ADRs/system designs in the same commit when real hardware or implementation evidence justifies a change.
---

# Roadmap & System Design Sync Check

Run this skill at the end of **every** coding, architecture, adapter, or CI task in `universal-cross-game-portal-runtime` before finishing or pushing.

## Step 1: Inspect What Changed
Run `git status` and `git diff` (staged + unstaged) to list every file and behavioral change made during the task.

Check whether the changes touch any of the following architectural surfaces:
- Host runtime, locomotion, portal math, depth occlusion, or compositor (`relay.py`, compositor/math modules)
- Wire protocol, framing, IPC, handle passing, or process supervision
- Engine adapters or manifests (`adapters.json`, `sun/`, `moon.py`, `adapters/*`)
- Benchmarking, telemetry schemas, or Phase 5 handoff FSM
- Windows or Linux testing environments (`.github/workflows/*`, `environments/*`, `tests/*`)

If **none** of those surfaces changed (e.g., typo fix, comment-only edit), skip to Step 4 and report `unchanged`.

## Step 2: Cross-Check Against Authoritative Docs
Compare the actual code changes against:
1. `docs/SYSTEM_DESIGN_AGENTS.md` (invariants `INV-01`–`INV-10`, exact formulas, wire schemas, sync ordering, FSM transitions)
2. `ROADMAP.md` (current phase deliverables, exit criteria, ADRs, risk register)
3. `docs/SYSTEM_DESIGN.md` (Mermaid architecture/sequence/FSM diagrams and component tables)
4. `environments/engines.json` & `environments/README.md` (if engines or OS test coverage changed)

## Step 3: Classify Every Delta & Act
For each discrepancy between the code and the docs, classify it into exactly one bucket:

### Bucket A — Accidental Drift (Code Bug / Oversight)
The code diverged from the spec without technical justification (e.g., wrong coordinate sign, skipped `glFlush`, hardcoded 2-slot assumption, broke backward traversal).
- **Action:** Fix the code to match `docs/SYSTEM_DESIGN_AGENTS.md` and re-run tests.

### Bucket B — Justified Architectural Update (Roadmap Was Wrong or Incomplete)
Real hardware data (e.g., RTX 3060 Ti benchmark), engine API behavior, or OS constraints proved the roadmap/design assumption inaccurate or suboptimal, **without** violating `INV-01`–`INV-10`.
- **Action:** Keep the improved code **and** update all affected docs in the **same commit**:
  1. Update `ROADMAP.md` (update the phase section and add/revise an ADR entry explaining *what* changed and *why*, with measured `[HW]`/`[SW]` evidence if applicable).
  2. Update `docs/SYSTEM_DESIGN_AGENTS.md` so future agents follow the new contract.
  3. Update `docs/SYSTEM_DESIGN.md` diagrams/tables so the visual design stays accurate.
  4. Update `environments/engines.json` / `environments/README.md` if platform or engine support changed.

### Bucket C — Vision or Scope Conflict (`INV-01`–`INV-10`)
The change would weaken or violate a non-negotiable invariant (e.g., dropping `--transport cpu`, adding pair-specific host edits, merging engines into one process, skipping playable builds, or breaking backward traversal).
- **Action:** **STOP.** Do not silently override the invariant or commit it. Present the trade-off to the user and ask for explicit approval first.

## Step 4: Emit the Mandatory Sync Summary
Include this exact compact block in your final response to the user:

```markdown
### Roadmap & Design Sync
- **ROADMAP.md**: `unchanged` | `updated (<brief summary + ADR ref>)`
- **System Design (`SYSTEM_DESIGN.md` & `SYSTEM_DESIGN_AGENTS.md`)**: `unchanged` | `updated (<brief summary>)`
- **Vision Invariants (`INV-01`–`INV-10`)**: `PASS` | `BLOCKED (awaiting user decision)`
```

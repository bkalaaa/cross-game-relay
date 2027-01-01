# Relay — Repository Agent Rules (Always On)

These rules apply automatically to every agent working in `universal-cross-game-portal-runtime`.

## 1. Read Before Architecting or Implementing
Before modifying runtime, protocol, graphics/GPU sync, portal math, adapter, or CI code, read:
- `docs/SYSTEM_DESIGN_AGENTS.md` — authoritative RFC-2119 specification, exact formulas, wire contracts, and non-negotiable vision invariants (`INV-01`–`INV-10`).
- `ROADMAP.md` — current phase scope, milestones, ADRs, and exit criteria.

## 2. Non-Negotiable Vision Invariants
Never silently violate `INV-01`–`INV-10` in `docs/SYSTEM_DESIGN_AGENTS.md`, including:
- Separate OS processes for each game engine.
- Universal adapter model: adding a new engine/game requires **one adapter** and **zero pair-specific host edits**.
- Keep inventories, quests, and combat local until a pair of games explicitly agrees on translation.
- Preserve `--transport cpu` (RGB8 reference path) permanently as the correctness oracle.
- Keep the demo playable at the end of every phase (including backward portal traversal).
- Always label results `[HW: <GPU>]` vs. `[SW: <renderer>]`; never treat software rendering or `16.67 ms` targets as measured GPU performance.

If a task seems to require breaking any vision invariant, **stop and ask the user** before making the change.

## 3. When Implementation Disagrees With the Roadmap
Deviating from `ROADMAP.md` or `docs/SYSTEM_DESIGN*.md` is **allowed** when real hardware measurements, engine quirks, or implementation findings prove a spec assumption wrong — **never silently**.
- Update `ROADMAP.md` (including an ADR entry + rationale), `docs/SYSTEM_DESIGN.md`, and `docs/SYSTEM_DESIGN_AGENTS.md` in the **same commit/PR** as the code change.

## 4. Mandatory End-of-Task Check
Before completing any task that modifies code, adapters, configuration, or CI workflows, you **MUST** activate and execute the **`roadmap-sync`** skill (`.agents/skills/roadmap-sync/SKILL.md`) and include its **Roadmap & Design Sync** summary in your final response.

## 5. Mandatory Opus 5.6 Implementer + Opus 5.6 Reviewer Workflow
Whenever implementing code changes in this repository:
1. Delegate implementation to a **fresh Opus 5.6 (`model: "opus"`) subagent**.
2. After implementation completes, invoke a **separate Opus 5.6 (`model: "opus"`) reviewer subagent** to audit the full diff against `docs/SYSTEM_DESIGN_AGENTS.md` and `ROADMAP.md`.
3. Resolve any blocking review findings and obtain reviewer approval before pushing.

## 6. Commit Messages
Every commit message MUST end with this trailer, and MUST NOT contain a `Claude-Session` line:

```text
Co-Authored-By: Brij <155278668+bkalaaa@users.noreply.github.com>
```

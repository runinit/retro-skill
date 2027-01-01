<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Lufox Digital GmbH -->

# ADR-014: Measure Gemini, Antigravity and OpenCode steering files in steering-size.py

**Status:** Proposed
**Date:** 2027-01-01
**Touches:** `skills/retro/scripts/steering-size.py`, `tests/test_steering_size.py`, `skills/retro/references/project-harness-inspection.md`, `commands/retro.md`

## Context

`scripts/steering-size.py` originally measured the repository root's `AGENTS.md`
and `CLAUDE.md`, plus `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` and (later)
`~/.agents/AGENTS.md`. Gemini, Antigravity and OpenCode also load steering
files on every turn that the script did not list:

- `<repo>/GEMINI.md` (loaded by Gemini and Antigravity)
- `~/.gemini/GEMINI.md` (global instructions for Gemini and Antigravity)
- `~/.config/opencode/AGENTS.md` (global instructions for OpenCode)

Because `--proposed TARGET=FILE` refuses any target not in the report,
proposing the ADR-013 pointer file (`--proposed GEMINI.md=...`) or measuring
growth in global Gemini/Antigravity or OpenCode rules failed with a non-zero
exit. It also left accidental rule accumulation inside `<repo>/GEMINI.md`
invisible in Phase 4b.

## Decision

Extend ADR-006's file list in `skills/retro/scripts/steering-size.py` without
superseding ADR-006:

1. With `--repo`, measure `<repo>/AGENTS.md` (with `imported_by_claude_md`),
   `<repo>/CLAUDE.md` and `<repo>/GEMINI.md` (3 repository-root files).
2. Always measure `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`,
   `~/.agents/AGENTS.md`, `~/.gemini/GEMINI.md` and
   `~/.config/opencode/AGENTS.md` (5 global files).
3. Keep all ADR-006 invariants unchanged: report-only (always exits 0 for
   measured sizes), `approx_tokens = bytes // 4`, symlink deduplication via
   `same_file_as`, shared `proposed_delta` for symlinked targets, and no size
   thresholds or gates.
4. Preserve ADR-013 unchanged: `<project>/GEMINI.md` remains a single-line
   pointer to `AGENTS.md`, never a second rule store. Measuring it lets
   `--proposed GEMINI.md=...` succeed and surfaces accidental rule drift when
   its line or byte count grows beyond the pointer.

## Ruled out

- **Superseding ADR-006.** The reporting contract, rationale and non-gating
  policy are unchanged; only the host coverage list expands.
- **Omitting `<repo>/GEMINI.md` because it is a pointer.** Rejecting it breaks
  `--proposed GEMINI.md=...` when creating the ADR-013 pointer and hides rules
  accidentally added to `GEMINI.md` instead of `AGENTS.md`.
- **Adding a special rule-drift gate or warning for `<repo>/GEMINI.md`.**
  ADR-006 keeps `steering-size.py` strictly a report, never a gate; the line
  and byte counts already make drift visible in Phase 4b.
- **Treating `<repo>/GEMINI.md` as a second rule store.** Contradicts ADR-013;
  `AGENTS.md` remains the only place project rules are written.

## Consequences

- `steering-size.py` now reports 8 entries with `--repo` (3 repository-root,
  5 global) and 5 entries without `--repo`.
- `--proposed` works for `GEMINI.md` (relative to `--repo`),
  `~/.gemini/GEMINI.md` and `~/.config/opencode/AGENTS.md`.
- A symlinked `<repo>/GEMINI.md -> AGENTS.md` records `same_file_as` and
  shares `proposed_delta` with `AGENTS.md`, matching `CLAUDE.md -> AGENTS.md`.
- ADR-006 stays in effect as written; `project-harness-inspection.md` and
  `commands/retro.md` list the expanded 8-file set.
- Nested `AGENTS.md` / `GEMINI.md` files and `<repo>/.claude/CLAUDE.md` remain
  out of scope, as in ADR-006.

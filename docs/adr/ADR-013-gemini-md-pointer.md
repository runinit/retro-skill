# ADR-013: GEMINI.md points at AGENTS.md, it is not a second rule store

**Status:** Proposed
**Date:** 2026-12-11
**Touches:** `skills/retro/references/destination-taxonomy.md`, `skills/retro/references/promote-mode.md`

## Context

retro routes a project-specific rule to `project-rule` in `<project>/AGENTS.md`.
That is the convention most agents read, but Gemini and Antigravity load their
own file name, `GEMINI.md`, so a rule written only to `AGENTS.md` does not
reach them. The taxonomy did not mention `GEMINI.md` at all, and Promote could
have mistaken it for a knowledge silo or a target.

## Decision

On Gemini and Antigravity, `project-rule` also ensures `<project>/GEMINI.md`
exists with a single pointer line to `AGENTS.md`
(`See AGENTS.md for the project rules.`). `AGENTS.md` remains the only place a
rule is written. Promote treats `GEMINI.md` as neither a silo nor a store: it
holds a pointer and nothing to drain.

## Ruled out

- **A full copy of the rule in both files.** Works even if the agent ignores
  pointers, but the two copies drift; the repo already pays for that failure
  with the signal-copy check.
- **GEMINI.md instead of AGENTS.md for those hosts.** Splits the project's rules
  by the agent that happened to run the retro, and contradicts "AGENTS.md
  everywhere".
- **No action.** Gemini and Antigravity silently miss every project rule retro
  materializes.

## Consequences

- One rule, one store, one pointer file per host that needs it.
- `tests/test_signal_copies.py` (DestinationDocs) checks that the taxonomy row
  still names `AGENTS.md` alone and that the pointer wording is present.
- If a host turns out to read `AGENTS.md` directly, the pointer step is dropped
  for it with no change to where rules live.
